"""nebius/SWE-agent-trajectories -> LTF (PRD 5.3).

Row schema (revision ``68195a14``, inspected 2026-11-29): ``instance_id``
(``<owner>__<repo>-<number>``), ``model_name``, ``target`` (resolved),
``exit_status``, ``trajectory`` = list of ``{role, text, ...}`` with roles
``system`` / ``user`` / ``ai``.

SWE-agent 0.x uses a text interface: each ``ai`` message ends with one fenced
code block holding the action, and the next ``user`` message is the
observation, followed by a state footer ``(Open file: ...)`` /
``(Current directory: ...)`` / ``bash-$``. The footer is scaffold state, not
tool output, so it is stripped before hashing; the open file it names is
added to ``goto`` / ``scroll_*`` arguments, whose result depends on it.

There is no timing (``timing_quality = none``), no token usage and no
per-call status signal (status is ``ok`` with ``status_source = none``).
"""

from __future__ import annotations

import re
import shlex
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
from lookahead.ltf.schema import Outcome, Session, Source
from lookahead.ltf.vocab import SWE_AGENT_COMMANDS, map_swe_agent_command

DATASET = "nebius/SWE-agent-trajectories"
LICENCE = "CC-BY-4.0"
AGENT = "swe-agent"

_INSTANCE_RE = re.compile(r"^(?P<owner>.+?)__(?P<repo>.+)-(?P<num>\d+)$")
_BLOCK_RE = re.compile(r"```[^\n`]*\n(.*?)```", re.S)
_FOOTER_RE = re.compile(
    r"\n*\(Open file: (?P<file>[^\n]*)\)\n\(Current directory: (?P<cwd>[^\n]*)\)\s*\n?bash-\$\s*$"
)


def repo_from_instance(instance_id: str) -> str | None:
    """``AnalogJ__lexicon-336`` -> ``AnalogJ/lexicon``."""
    m = _INSTANCE_RE.match(instance_id)
    return f"{m['owner']}/{m['repo']}" if m else None


def extract_action(text: str) -> str | None:
    """The action: contents of the last fenced code block, or ``None``."""
    blocks = _BLOCK_RE.findall(text)
    if not blocks:
        return None
    action: str = blocks[-1].strip("\n")
    return action if action.strip() else None


def split_footer(observation: str) -> tuple[str, str | None, str | None]:
    """Strip the SWE-agent state footer: ``(text, open_file, cwd)``."""
    m = _FOOTER_RE.search(observation)
    if not m:
        return observation, None, None
    f = m["file"].strip()
    return observation[: m.start()], (None if f in {"", "n/a"} else f), m["cwd"].strip()


def _tokens(line: str) -> tuple[list[str], bool]:
    try:
        return shlex.split(line), False
    except ValueError:
        return line.split(), True


def parse_action(action: str, open_file: str | None) -> tuple[str, dict[str, JsonValue], bool]:
    """``(tool_raw, args, parse_error)`` for one SWE-agent action."""
    first, _, rest = action.partition("\n")
    toks, bad = _tokens(first.strip())
    word = toks[0] if toks else ""
    if word not in SWE_AGENT_COMMANDS:
        return "bash", {"command": action}, False
    a = toks[1:]

    def at(i: int) -> str | None:
        return a[i] if len(a) > i else None

    args: dict[str, JsonValue] = {"command": word}
    if word == "open":
        args.update(path=at(0), line=at(1))
    elif word == "goto":
        args.update(line=at(0), path=open_file)
    elif word in {"scroll_up", "scroll_down"}:
        args["path"] = open_file
    elif word == "create":
        args["path"] = at(0)
    elif word == "edit":
        body = rest
        end = body.rfind("end_of_edit")
        if end >= 0:
            body = body[:end]
        args.update(range=at(0), path=open_file, body=body)
    elif word in {"search_dir", "search_file", "find_file"}:
        key = "name" if word == "find_file" else "term"
        path = at(1) if word != "search_file" else (at(1) or open_file)
        args.update({key: at(0), "path": path})
    return word, {k: v for k, v in args.items() if v is not None}, bad


def parse_row(row: dict[str, Any], stats: DatasetIngestStats, revision: str = "unknown") -> Session:
    instance_id = str(row.get("instance_id") or "")
    repo = repo_from_instance(instance_id)
    msgs = [m for m in (row.get("trajectory") or []) if isinstance(m, dict)]
    prompt: str | None = None
    turns: list[RawTurn] = []
    open_file: str | None = None
    first_cwd: str | None = None
    pending: RawCall | None = None
    n = 0
    for m in msgs:
        role, text = m.get("role"), m.get("text") or ""
        if role == "ai":
            pending = None
            action = extract_action(text)
            if action is None:
                turns.append(RawTurn(stop_reason="end_turn", no_action=True))
                stats.no_action_turns += 1
                continue
            tool_raw, args, bad = parse_action(action, open_file)
            if bad:
                stats.args_parse_errors += 1
            pending = RawCall(
                call_id=f"{instance_id}:{n}", tool_raw=tool_raw, args=args, args_parse_error=bad
            )
            n += 1
            turns.append(RawTurn(calls=[pending], stop_reason="tool_use"))
        elif role == "user":
            obs, f, cwd = split_footer(text)
            if cwd is not None:
                open_file = f
                first_cwd = first_cwd or cwd
            if pending is not None:
                pending.output = obs
                pending = None
            elif prompt is None and not turns:
                prompt = text
            else:
                stats.unmatched_results += 1
    stats.missing_results += sum(1 for t in turns for c in t.calls if c.output is None)
    repo_root = first_cwd or (f"/{repo.split('/', 1)[1]}" if repo else None)
    file, rown = str(row.get(PROVENANCE_FILE, "")), int(row.get(PROVENANCE_ROW, stats.rows))
    rev = str(row.get(PROVENANCE_REVISION) or revision)
    target = row.get("target")
    info = TrajectoryInfo(
        session_id=dataset_session_id(DATASET, rev, file, rown),
        source=Source.NEBIUS_SWE_AGENT,
        agent=AGENT,
        model=row.get("model_name"),
        repo_id=github_repo_id(repo or instance_id),
        task_id=instance_id or None,
        outcome=(
            Outcome.RESOLVED
            if target is True
            else Outcome.UNRESOLVED
            if target is False
            else Outcome.UNKNOWN
        ),
        licence=LICENCE,
        repo_root=repo_root,
        prompt=prompt,
        meta={
            "dataset": DATASET,
            "revision": rev,
            "file": file,
            "row": rown,
            "scaffold": "sweagent",
            "interface": "text",
            "exit_status": row.get("exit_status"),
            "n_messages": len(msgs),
            "repo_parsed": repo is not None,
        },
    )
    return build_session(info, turns, map_swe_agent_command)


def ingest(
    paths: list[Path], out: str | Path, revision: str = "unknown", limit: int | None = None
) -> DatasetIngestStats:
    return ingest_files(paths, out, lambda r, s: parse_row(r, s, revision), limit=limit)
