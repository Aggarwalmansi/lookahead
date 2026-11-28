"""Claude Code session-log ingester (PRD Section 5.1).

Reads ``~/.claude/projects/<encoded-project>/<session-id>.jsonl`` (and
subagent transcripts under ``<session-id>/subagents/agent-<id>.jsonl``) and
produces LTF sessions with ``timing_quality = approximate``.

The format is undocumented. Observed on Claude Code 2.1.3xx (see
``tests/fixtures/claude_code``):

* One API response (``message.id``) is split across several ``assistant``
  records, one per content block, each repeating the same ``usage``. Usage
  is counted once per ``message.id``.
* ``assistant.requestRef`` points at an ``api-request`` record whose
  timestamp is when the request was sent; used as ``t_request`` when present.
* Tool results are ``user`` records with ``tool_result`` blocks; denial is
  marked by ``toolDenialKind`` or ``permissionDecision.decision == "reject"``,
  interruption by ``toolUseResult.interrupted``.

Timing (approximate): tool ``t_issue = t_start`` = timestamp of the record
holding the ``tool_use`` block; ``t_end`` = timestamp of its ``tool_result``.
Permission-prompt waits are inside tool time (known bias); calls where the
user was prompted carry ``output_features.permission_prompted``.

Parsing is tolerant: bad lines and unknown record types are counted, never
raised. No content is stored (ADR 0002).
"""

from __future__ import annotations

import glob
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from lookahead.log import get_logger
from lookahead.ltf.canonical import (
    args_key,
    canonical_json,
    canonical_path,
    make_repo_id,
    make_session_id,
    sha256_hex,
    short_hash,
)
from lookahead.ltf.schema import (
    Event,
    EventKind,
    LLMCall,
    Outcome,
    Session,
    Source,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)
from lookahead.ltf.vocab import CLAUDE_CODE_VOLATILE, map_claude_code

log = get_logger(__name__)

#: Record types this ingester reads.
USED_TYPES = frozenset({"assistant", "user", "system", "api-request"})
#: Record types seen in real logs that carry nothing the ingester needs.
IGNORED_TYPES = frozenset(
    {
        "attachment",
        "summary",
        "file-history-snapshot",
        "file-history-delta",
        "queue-operation",
        "custom-title",
        "last-prompt",
        "agent-name",
        "mode",
        "relocated",
        "atis-latch",
        "api-request-blob",
        "api-request-shape",
        "data-flow-records",
        "data-flow-incomplete",
        "tools-used",
        "derived-from",
        "cost-state",
    }
)

_TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\)|^\s+at .+\(.+:\d+:\d+\)$", re.M)
_TEST_FAILED_RE = re.compile(
    r"\b\d+ failed\b|^FAILED |^FAIL[: ]|^--- FAIL|\bTests? failed\b|npm ERR! Test failed", re.M
)
_PATH_RE = re.compile(
    r"(?<![\w/.-])(/?(?:[\w.-]+/)*[\w-][\w.-]*\.(?:py|pyi|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|"
    r"c|h|cc|cpp|hpp|rb|php|cs|swift|md|rst|json|yaml|yml|toml|txt|cfg|ini|sh|html|css|sql))"
    r"(?![\w])"
)


@dataclass
class IngestStats:
    path: str = ""
    records: int = 0
    bad_lines: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    unknown_types: dict[str, int] = field(default_factory=dict)
    ignored_types: dict[str, int] = field(default_factory=dict)
    versions: dict[str, int] = field(default_factory=dict)
    tool_uses: int = 0
    matched: int = 0
    unmatched_tool_use_ids: list[str] = field(default_factory=list)
    orphan_result_ids: list[str] = field(default_factory=list)


@dataclass
class IngestResult:
    session: Session
    stats: IngestStats


def _parse_ts(v: object) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def _result_text(content: object) -> tuple[str, bool]:
    """Flatten tool_result content to text; also report whether it had images."""
    if isinstance(content, str):
        return content, False
    has_image = False
    parts: list[str] = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(str(b.get("text", "")))
                elif b.get("type") == "image":
                    has_image = True
    return "\n".join(parts), has_image


def output_features(text: str, repo_root: str | None) -> dict[str, JsonValue]:
    """Small derived signals from tool output. Paths are stored as hashes."""
    paths = sorted({canonical_path(m, repo_root) for m in _PATH_RE.findall(text)})
    return {
        "has_traceback": bool(_TRACEBACK_RE.search(text)),
        "test_failed": bool(_TEST_FAILED_RE.search(text)),
        "n_paths_mentioned": len(paths),
        "paths_mentioned_hashes": [short_hash(p) for p in paths],
    }


@dataclass
class _Msg:
    mid: str
    first_ts: datetime
    last_ts: datetime
    usage: dict[str, Any]
    model: str | None
    stop_reason: str | None
    request_ts: datetime | None
    prev_input_ts: datetime | None
    tool_uses: list[tuple[dict[str, Any], datetime]] = field(default_factory=list)
    tool_use_ids: set[str] = field(default_factory=set)


@dataclass
class _Result:
    ts: datetime | None
    block: dict[str, Any]
    record: dict[str, Any]


def _iter_json(path: Path, stats: IngestStats) -> Iterable[dict[str, Any]]:
    import json

    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                stats.bad_lines += 1
                continue
            if not isinstance(obj, dict):
                stats.bad_lines += 1
                continue
            yield obj


def _source_ids(path: Path, root: Path) -> tuple[str, str, bool, str | None]:
    """Return (relative path, source id, is_subagent, parent source id)."""
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = path.name
    if path.parent.name == "subagents":
        agent = path.stem.removeprefix("agent-")
        return rel, agent, True, path.parent.parent.name
    return rel, path.stem, False, None


def parse_file(path: str | Path, projects_root: str | Path | None = None) -> IngestResult:
    """Parse one session (or subagent) log into an LTF session."""
    path = Path(path)
    root = Path(projects_root) if projects_root is not None else path.parent.parent
    stats = IngestStats(path=str(path))
    by_type: Counter[str] = Counter()
    versions: Counter[str] = Counter()
    unknown: Counter[str] = Counter()
    ignored: Counter[str] = Counter()

    msgs: dict[str, _Msg] = {}
    msg_order: list[str] = []
    results: dict[str, _Result] = {}
    result_order: list[str] = []
    api_req: dict[str, datetime] = {}
    raw_events: list[tuple[EventKind, datetime | None, str | None, dict[str, JsonValue]]] = []
    timestamps: list[datetime] = []
    last_input_ts: datetime | None = None
    cwd: str | None = None
    session_src_id: str | None = None
    agent_id: str | None = None
    split = False

    for r in _iter_json(path, stats):
        stats.records += 1
        t = r.get("type")
        tname = t if isinstance(t, str) else "<none>"
        by_type[tname] += 1
        if isinstance(r.get("version"), str):
            versions[r["version"]] += 1
        ts = _parse_ts(r.get("timestamp"))
        if ts is not None:
            timestamps.append(ts)
        if cwd is None and isinstance(r.get("cwd"), str):
            cwd = r["cwd"]
        if session_src_id is None and isinstance(r.get("sessionId"), str):
            session_src_id = r["sessionId"]
        if agent_id is None and isinstance(r.get("agentId"), str):
            agent_id = r["agentId"]

        if tname not in USED_TYPES:
            (ignored if tname in IGNORED_TYPES else unknown)[tname] += 1
            continue

        if tname == "api-request":
            if isinstance(r.get("id"), str) and ts is not None:
                api_req[r["id"]] = ts
        elif tname == "assistant":
            m = r.get("message")
            if not isinstance(m, dict) or ts is None:
                continue
            raw_mid = m.get("id")
            mid: str = raw_mid if isinstance(raw_mid, str) else f"_noid_{stats.records}"
            raw_usage = m.get("usage")
            ref = r.get("requestRef")
            if mid not in msgs:
                msgs[mid] = _Msg(
                    mid=mid,
                    first_ts=ts,
                    last_ts=ts,
                    usage=raw_usage if isinstance(raw_usage, dict) else {},
                    model=m.get("model") if isinstance(m.get("model"), str) else None,
                    stop_reason=m.get("stop_reason"),
                    request_ts=api_req.get(ref) if isinstance(ref, str) else None,
                    prev_input_ts=last_input_ts,
                )
                msg_order.append(mid)
            else:
                split = True
                msg = msgs[mid]
                msg.last_ts = max(msg.last_ts, ts)
                if m.get("stop_reason") is not None:
                    msg.stop_reason = m.get("stop_reason")
                if isinstance(m.get("usage"), dict):
                    msg.usage = m["usage"]
            msg = msgs[mid]
            content = m.get("content")
            for b in content if isinstance(content, list) else []:
                if (
                    isinstance(b, dict)
                    and b.get("type") == "tool_use"
                    and isinstance(b.get("id"), str)
                    and b["id"] not in msg.tool_use_ids
                ):
                    msg.tool_use_ids.add(b["id"])
                    msg.tool_uses.append((b, ts))
        elif tname == "user":
            m = r.get("message")
            content = m.get("content") if isinstance(m, dict) else None
            blocks = (
                [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
                if isinstance(content, list)
                else []
            )
            if blocks:
                for b in blocks:
                    tid = b.get("tool_use_id")
                    if isinstance(tid, str) and tid not in results:
                        results[tid] = _Result(ts=ts, block=b, record=r)
                        result_order.append(tid)
                if ts is not None:
                    last_input_ts = ts
            elif not r.get("isMeta") and not r.get("isCompactSummary"):
                text, _ = _result_text(content)
                src = r.get("promptSource")
                raw_events.append(
                    (
                        EventKind.USER_PROMPT,
                        ts,
                        None,
                        {
                            "source": src if isinstance(src, str) else "user",
                            "bytes": len(text.encode("utf-8")),
                        },
                    )
                )
                if ts is not None:
                    last_input_ts = ts
        elif tname == "system" and r.get("subtype") == "compact_boundary":
            raw_events.append((EventKind.COMPACTION, ts, None, {}))

    stats.by_type = dict(by_type)
    stats.versions = dict(versions)
    stats.unknown_types = dict(unknown)
    stats.ignored_types = dict(ignored)

    rel, src_id, is_sub, parent_src = _source_ids(path, root)
    started = min(timestamps) if timestamps else None
    ended = max(timestamps) if timestamps else None

    def rel_t(x: datetime | None) -> float | None:
        if x is None or started is None:
            return None
        return round((x - started).total_seconds(), 6)

    steps: list[Step] = []
    models: Counter[str] = Counter()
    matched_ids: set[str] = set()
    for i, mid in enumerate(msg_order):
        msg = msgs[mid]
        if msg.model:
            models[msg.model] += 1
        req = msg.request_ts if msg.request_ts is not None else msg.prev_input_ts
        if req is not None and req > msg.last_ts:
            req = None
        u = msg.usage
        llm = LLMCall(
            step_idx=i,
            t_request=rel_t(req),
            t_end=rel_t(msg.last_ts),
            input_tokens=_int(u.get("input_tokens")),
            cache_read_tokens=_int(u.get("cache_read_input_tokens")),
            cache_write_tokens=_int(u.get("cache_creation_input_tokens")),
            cache_write_1h_tokens=_cache_1h(u),
            output_tokens=_int(u.get("output_tokens")),
            model=msg.model,
            stop_reason=msg.stop_reason if isinstance(msg.stop_reason, str) else None,
        )
        calls: list[ToolCall] = []
        for block, use_ts in msg.tool_uses:
            tid = block["id"]
            calls.append(_tool_call(block, use_ts, i, results.get(tid), cwd, rel_t, raw_events))
            if tid in results:
                matched_ids.add(tid)
        steps.append(Step(step_idx=i, llm_call=llm, tool_calls=calls))

    all_ids = [tid for mid in msg_order for tid in (b["id"] for b, _ in msgs[mid].tool_uses)]
    stats.tool_uses = len(all_ids)
    stats.matched = len(matched_ids)
    stats.unmatched_tool_use_ids = [t for t in all_ids if t not in matched_ids]
    stats.orphan_result_ids = [t for t in result_order if t not in set(all_ids)]

    events = [
        Event(kind=k, t=rel_t(ts), call_id=cid, data=data)
        for k, ts, cid, data in sorted(
            raw_events, key=lambda e: (e[1] is None, e[1] or started or datetime.min)
        )
    ]
    session_id = make_session_id(rel, src_id)
    parent_id = None
    if is_sub and parent_src is not None:
        parent_rel = Path(rel).parent.parent.as_posix() + ".jsonl"
        parent_id = make_session_id(parent_rel, parent_src)

    meta: dict[str, JsonValue] = {
        "source_session_id": session_src_id or src_id,
        "is_subagent": is_sub,
        "format": {
            "versions": list[JsonValue](sorted(versions)),
            "split_messages": split,
            "api_request_records": bool(api_req),
        },
        "record_counts": dict(by_type),
        "unknown_record_types": dict(unknown),
        "bad_lines": stats.bad_lines,
        "unmatched_tool_uses": len(stats.unmatched_tool_use_ids),
        "orphan_tool_results": len(stats.orphan_result_ids),
        "tokens_est_method": "ceil(utf8_bytes/4)",
    }
    if is_sub:
        meta["agent_id"] = agent_id or src_id

    session = Session(
        session_id=session_id,
        source=Source.CLAUDE_CODE_LOG,
        agent="claude-code",
        agent_version=versions.most_common(1)[0][0] if versions else None,
        model=models.most_common(1)[0][0] if models else None,
        provider="anthropic",
        repo_id=make_repo_id(cwd or rel),
        parent_session_id=parent_id,
        started_at=started,
        ended_at=ended,
        outcome=Outcome.UNKNOWN,
        timing_quality=TimingQuality.APPROXIMATE if started else TimingQuality.NONE,
        meta=meta,
        steps=steps,
        events=events,
    )
    if unknown or stats.bad_lines or stats.unmatched_tool_use_ids or stats.orphan_result_ids:
        log.warning(
            "claude_code_log.format_summary",
            path=rel,
            unknown_types=dict(unknown),
            bad_lines=stats.bad_lines,
            unmatched=len(stats.unmatched_tool_use_ids),
            orphans=len(stats.orphan_result_ids),
        )
    return IngestResult(session=session, stats=stats)


def _cache_1h(usage: dict[str, Any]) -> int | None:
    """1-hour cache writes from ``usage.cache_creation`` (newer logs only)."""
    cc = usage.get("cache_creation")
    if not isinstance(cc, dict):
        return None
    h = _int(cc.get("ephemeral_1h_input_tokens"))
    total = _int(usage.get("cache_creation_input_tokens"))
    if h is None or total is None:
        return None
    return min(h, total)


def _int(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _tool_call(
    block: dict[str, Any],
    use_ts: datetime,
    step_idx: int,
    res: _Result | None,
    cwd: str | None,
    rel_t: Any,
    raw_events: list[tuple[EventKind, datetime | None, str | None, dict[str, JsonValue]]],
) -> ToolCall:
    name = str(block.get("name", ""))
    raw_input = block.get("input", {})
    mapping = map_claude_code(name, raw_input)
    args_c = canonical_json(
        raw_input, repo_root=cwd, extra_volatile=CLAUDE_CODE_VOLATILE.get(name, frozenset())
    )
    tid = block["id"]
    t_issue = rel_t(use_ts)
    feats: dict[str, JsonValue] = {}
    status = ToolStatus.CANCELLED
    t_end = None
    out_bytes = out_sha = out_tok = None
    if res is None:
        feats["result_missing"] = True
    else:
        r = res.record
        text, has_image = _result_text(res.block.get("content", ""))
        data = text.encode("utf-8")
        out_bytes, out_sha = len(data), sha256_hex(data)
        out_tok = math.ceil(len(data) / 4)
        feats.update(output_features(text, cwd))
        if has_image:
            feats["has_image"] = True
        tur = r.get("toolUseResult")
        pd = r.get("permissionDecision")
        decision = pd.get("decision") if isinstance(pd, dict) else None
        if r.get("toolDenialKind") or decision == "reject":
            status = ToolStatus.DENIED
        elif isinstance(tur, dict) and tur.get("interrupted") is True:
            status = ToolStatus.CANCELLED
        elif res.block.get("is_error") is True:
            status = ToolStatus.ERROR
        else:
            status = ToolStatus.OK
        if isinstance(tur, dict) and isinstance(tur.get("agentId"), str):
            feats["subagent_id"] = tur["agentId"]
        if isinstance(pd, dict):
            source = pd.get("source")
            if isinstance(source, str) and source.startswith("user"):
                feats["permission_prompted"] = True
            raw_events.append(
                (
                    EventKind.PERMISSION_DECISION,
                    res.ts,
                    tid,
                    {
                        "decision": str(decision),
                        "source": str(source),
                    },
                )
            )
        end = rel_t(res.ts)
        t_end = end if end is not None and t_issue is not None and end >= t_issue else None
    return ToolCall(
        call_id=tid,
        step_idx=step_idx,
        batch_idx=0,
        tool_raw=name,
        tool=mapping.tool,
        server=mapping.server,
        args_canonical=args_c,
        args_key=args_key(mapping.tool.value, args_c),
        effect=mapping.effect,
        t_issue=t_issue,
        t_start=t_issue,
        t_end=t_end,
        status=status,
        output_bytes=out_bytes,
        output_sha256=out_sha,
        output_tokens_est=out_tok,
        output_features=feats,
    )


def discover(
    projects_root: str | Path, since_mtime: float | None = None, project: str | None = None
) -> list[Path]:
    """Session logs under ``projects_root``: each main log, then its subagents.
    ``project`` limits the search to one encoded project directory."""
    root = Path(projects_root)
    if not root.is_dir():
        return []
    out: list[Path] = []
    for main in sorted(root.glob(f"{glob.escape(project) if project else '*'}/*.jsonl")):
        subs = sorted((main.parent / main.stem / "subagents").glob("*.jsonl"))
        for p in [main, *subs]:
            if since_mtime is None or p.stat().st_mtime >= since_mtime:
                out.append(p)
    return out


def ingest_dir(
    projects_root: str | Path, since_mtime: float | None = None, project: str | None = None
) -> list[IngestResult]:
    """Ingest every session under ``projects_root``, linking subagents to parents."""
    results = [parse_file(p, projects_root) for p in discover(projects_root, since_mtime, project)]
    by_id = {r.session.session_id: r for r in results}
    for r in results:
        s = r.session
        if s.parent_session_id and s.parent_session_id in by_id:
            agent = s.meta.get("agent_id")
            for c in by_id[s.parent_session_id].session.tool_calls():
                if c.output_features.get("subagent_id") == agent:
                    s.meta = {**s.meta, "parent_call_id": c.call_id}
                    break
    return results
