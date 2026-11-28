"""nvidia/Open-SWE-Traces -> LTF (PRD 5.3).

Row schema (revision ``4fa4c2ae``, inspected 2026-11-29): ``instance_id``,
``repo`` (``owner/repo``), ``license`` (of the task repo), ``language``,
``trajectory_id``, ``messages`` (OpenAI chat format: ``role`` / ``content`` /
``reasoning_content`` / ``tool_calls[{id, function{name, arguments}}]``),
``tools``, ``resolved`` (1 / 0 / -1), ``metadata`` (category, teacher model,
patches), ``hf_dataset_name`` (task source).

Five scaffolds, one directory each under ``data/``: ``sweagent``,
``openhands``, ``claudecode``, ``opencode``, ``minisweagent``. The scaffold is
taken from the ``_file`` provenance path.

``tool`` messages carry no ``tool_call_id``, so results are matched by
position: the ``tool`` messages after an assistant message answer its calls
in order. Extra results are counted (``unmatched_results``), missing ones
become ``cancelled`` with ``result_missing``.

Per-call status signals found in the data (PRD open question 4):

* ``openhands``: ``[Command finished with exit code N]`` -> ``exit_code``;
* ``minisweagent``: tool content is JSON ``{returncode, output}`` ->
  ``returncode`` (the ``output`` field is what is hashed);
* ``claudecode``: ``<tool_use_error>`` -> ``tool_use_error``;
* ``sweagent``, ``opencode``: none (``status_source = none``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from lookahead.ingest.dataset_common import (
    PROVENANCE_FILE,
    PROVENANCE_REVISION,
    PROVENANCE_ROW,
    DatasetIngestStats,
    dataset_session_id,
    github_repo_id,
    ingest_files,
)
from lookahead.ingest.trajectory import RawCall, RawTurn, TrajectoryInfo, build_session
from lookahead.ltf.schema import Outcome, Session, Source, ToolStatus
from lookahead.ltf.vocab import (
    SCAFFOLD_VOLATILE,
    is_known_scaffold_tool,
    map_scaffold_tool,
)

DATASET = "nvidia/Open-SWE-Traces"
LICENCE = "CC-BY-4.0"
SCAFFOLDS = ("sweagent", "openhands", "claudecode", "opencode", "minisweagent")
AGENT_NAMES = {
    "sweagent": "swe-agent",
    "openhands": "openhands",
    "claudecode": "claude-code",
    "opencode": "opencode",
    "minisweagent": "mini-swe-agent",
}

_EXIT_RE = re.compile(r"\[Command finished with exit code (-?\d+)\]")
_ROOT_WS_RE = re.compile(r"/workspace/[^/\s\"'\\]+")


def scaffold_of(file: str) -> str:
    """``data/<scaffold>/<model>/...`` -> scaffold (``unknown`` otherwise)."""
    parts = file.split("/")
    if len(parts) > 1 and parts[0] == "data" and parts[1] in SCAFFOLDS:
        return parts[1]
    return "unknown"


def model_dir_of(file: str) -> str | None:
    parts = file.split("/")
    return parts[2] if len(parts) > 2 and parts[0] == "data" else None


def parse_arguments(raw: object) -> tuple[JsonValue, bool]:
    if isinstance(raw, dict):
        return raw, False
    if isinstance(raw, str):
        if not raw.strip():
            return {}, False
        try:
            val = json.loads(raw)
        except ValueError:
            return {"_unparsed_sha_input": raw}, True
        return (val if isinstance(val, dict) else {"_value": val}), False
    return {}, raw is not None


def tool_output(scaffold: str, content: str) -> tuple[str, ToolStatus | None, str]:
    """``(text_to_hash, status, status_source)`` for one tool message."""
    if scaffold == "openhands":
        m = _EXIT_RE.search(content)
        if m:
            return content, (ToolStatus.OK if m[1] == "0" else ToolStatus.ERROR), "exit_code"
    elif scaffold == "minisweagent":
        try:
            obj = json.loads(content)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and isinstance(obj.get("returncode"), int):
            out = obj.get("output")
            text = out if isinstance(out, str) else content
            return (
                text,
                (ToolStatus.OK if obj["returncode"] == 0 else ToolStatus.ERROR),
                ("returncode"),
            )
    elif scaffold == "claudecode":
        if "<tool_use_error>" in content[:200]:
            return content, ToolStatus.ERROR, "tool_use_error"
    elif scaffold == "sweagent" and content.startswith("OBSERVATION:"):
        return content[len("OBSERVATION:") :].lstrip("\n"), None, "none"
    return content, None, "none"


def detect_repo_root(msgs: list[dict[str, Any]]) -> str | None:
    """``/workspace/<repo-dir>`` (OpenHands) or ``/testbed`` (the others),
    found in the system prompt or the first tool arguments."""
    seen = 0
    for m in msgs:
        texts: list[str] = []
        if m.get("role") == "system" and isinstance(m.get("content"), str):
            texts.append(m["content"])
        for c in m.get("tool_calls") or []:
            fn = (c or {}).get("function") or {}
            if isinstance(fn.get("arguments"), str):
                texts.append(fn["arguments"])
                seen += 1
        for t in texts:
            ws = _ROOT_WS_RE.search(t)
            if ws:
                return ws[0]
            if "/testbed" in t:
                return "/testbed"
        if seen >= 8:
            break
    return None


def parse_row(row: dict[str, Any], stats: DatasetIngestStats, revision: str = "unknown") -> Session:
    file = str(row.get(PROVENANCE_FILE, ""))
    scaffold = scaffold_of(file)
    msgs = [m for m in (row.get("messages") or []) if isinstance(m, dict)]
    traj_id = str(row.get("trajectory_id") or "")
    prompt: str | None = None
    turns: list[RawTurn] = []
    queue: list[RawCall] = []
    n_user = 0
    for m in msgs:
        role = m.get("role")
        content = m.get("content")
        text = content if isinstance(content, str) else ""
        if role == "assistant":
            queue = []
            calls = [c for c in (m.get("tool_calls") or []) if isinstance(c, dict)]
            turn = RawTurn(stop_reason="tool_use" if calls else "end_turn")
            for j, c in enumerate(calls):
                fn = c.get("function") or {}
                name = str(fn.get("name") or "")
                args, bad = parse_arguments(fn.get("arguments"))
                if bad:
                    stats.args_parse_errors += 1
                if not is_known_scaffold_tool(scaffold, name):
                    stats.unknown_tools[f"{scaffold}:{name}"] += 1
                cid = c.get("id")
                rc = RawCall(
                    call_id=str(cid) if cid else f"{traj_id}:{len(turns)}:{j}",
                    tool_raw=name,
                    args=args,
                    args_parse_error=bad,
                )
                turn.calls.append(rc)
                queue.append(rc)
            turns.append(turn)
        elif role == "tool":
            if queue:
                rc = queue.pop(0)
                rc.output, rc.status, rc.status_source = tool_output(scaffold, text)
            else:
                stats.unmatched_results += 1
        elif role == "user":
            n_user += 1
            if prompt is None and not turns:
                prompt = text
    stats.missing_results += sum(1 for t in turns for c in t.calls if c.output is None)
    repo = str(row.get("repo") or "")
    resolved = row.get("resolved")
    md = row.get("metadata") or {}
    teacher = md.get("teacher_model") or {} if isinstance(md, dict) else {}
    rown = int(row.get(PROVENANCE_ROW, stats.rows))
    rev = str(row.get(PROVENANCE_REVISION) or revision)
    info = TrajectoryInfo(
        session_id=dataset_session_id(DATASET, rev, file, rown),
        source=Source.OPEN_SWE_TRACES,
        agent=AGENT_NAMES.get(scaffold, scaffold),
        model=teacher.get("name") if isinstance(teacher, dict) else None,
        repo_id=github_repo_id(repo or str(row.get("instance_id") or traj_id)),
        task_id=row.get("instance_id"),
        outcome=(
            Outcome.RESOLVED
            if resolved == 1
            else Outcome.UNRESOLVED
            if resolved == 0
            else Outcome.UNKNOWN
        ),
        licence=LICENCE,
        repo_root=detect_repo_root(msgs),
        prompt=prompt,
        meta={
            "dataset": DATASET,
            "revision": rev,
            "file": file,
            "row": rown,
            "scaffold": scaffold,
            "model_dir": model_dir_of(file),
            "trajectory_id": traj_id or None,
            "task_source": row.get("hf_dataset_name"),
            "task_repo_licence": row.get("license"),
            "language": row.get("language"),
            "category": md.get("category") if isinstance(md, dict) else None,
            "reasoning_effort": (
                teacher.get("reasoning_effort") if isinstance(teacher, dict) else None
            ),
            "n_messages": len(msgs),
            "n_user_messages": n_user,
        },
    )
    return build_session(
        info, turns, lambda t, a: map_scaffold_tool(scaffold, t, a), SCAFFOLD_VOLATILE.get(scaffold)
    )


def ingest(
    paths: list[Path], out: str | Path, revision: str = "unknown", limit: int | None = None
) -> DatasetIngestStats:
    return ingest_files(paths, out, lambda r, s: parse_row(r, s, revision), limit=limit)
