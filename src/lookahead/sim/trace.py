"""Recorded sessions as the simulator replays them (PRD 12.1).

A :class:`SimSession` holds:
- the predictor's view of the session, ``seq``, the same
  :class:`~lookahead.predict.events.Seq` day 6 and 7 trained and evaluated
  on;
- per step, the LLM time, the model and the tool calls.

Each :class:`SimCall` carries:
- its predictor event (canonical tool, ``sig``, path hash);
- its **kind** for the engine: what it reads, whether it writes, whether
  it may be speculated;
- its recorded duration, when the trace has timing.

**Kinds.** These come from the day-8 effect model, applied to what a trace
records:

- ``file``: ``read_file`` with a path. The engine call is the built-in
  ``read_file``, and the read-set is that file (E0).
- ``tree``: listing, searching, git reads, and shell commands the
  classifier calls E0. The engine call is the built-in ``search_text``,
  and the read-set is the whole tree (E0).
- ``test``: ``run_tests`` with no command, and any shell command the
  classifier calls E1. The engine call is the built-in ``run_tests``, and
  the read-set is the repo's content (E1).
- ``write``: ``edit_file`` / ``write_file`` with a path. The engine call is
  the MCP filesystem ``write_file``; E4, fencing that file.
- ``net``: web fetch, web search, MCP reads. The engine call is MCP
  fetch; E3, never speculated, no fence.
- ``inert``: todo lists and ``submit``. A no-op: not speculated, no fence.
- ``unknown``: everything else (shell writes, sub-agents, ``other``).
  Unregistered, so UNKNOWN, which fences everything.

Paths are the traces' path hashes, so the simulated file system has one
file per hash.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lookahead.effects.shell import classify_shell
from lookahead.engine.types import BUILTIN_PACKAGE, ToolCall
from lookahead.ltf.schema import Effect
from lookahead.predict.events import END, Call, Seq, _call, _end, agent_id

FS_PACKAGE = "@modelcontextprotocol/server-filesystem"
FETCH_PACKAGE = "mcp-server-fetch"
SIM_SERVER = "sim"

TREE_TOOLS = frozenset({"list_dir", "search_text", "search_files"})
SHELL_TOOLS = frozenset(
    {"run_shell_read", "run_shell_write", "run_tests", "run_build", "run_lint", "git_read",
     "git_write"}
)  # fmt: skip
NET_TOOLS = frozenset({"web_fetch", "web_search", "mcp_read"})
INERT_TOOLS = frozenset({"todo", "submit"})
SPECULABLE_KINDS = frozenset({"file", "tree", "test"})


def kind_of(tool: str, path: str | None, command: str | None) -> str:
    """The engine kind of one recorded call (see the module table)."""
    if tool == "read_file":
        return "file" if path else "tree"
    if tool in TREE_TOOLS:
        return "tree"
    if tool in SHELL_TOOLS:
        if command is None:
            return {"run_tests": "test", "git_read": "tree"}.get(tool, "unknown")
        eff = classify_shell(command).effect
        if eff is Effect.LOCAL_READ:
            return "tree"
        if eff is Effect.HERMETIC_COMPUTE:
            return "test"
        return "unknown"
    if tool in ("edit_file", "write_file"):
        return "write" if path else "unknown"
    if tool in NET_TOOLS:
        return "net"
    if tool in INERT_TOOLS:
        return "inert"
    return "unknown"


def engine_call(kind: str, sig: str, path: str | None) -> ToolCall:
    """The engine-side call for a (kind, sig, path); equal inputs give equal keys."""
    if kind == "file":
        return ToolCall("lookahead", "read_file", {"path": path, "sig": sig}, BUILTIN_PACKAGE)
    if kind == "tree":
        return ToolCall("lookahead", "search_text", {"pattern": sig, "path": "."}, BUILTIN_PACKAGE)
    if kind == "test":
        return ToolCall("lookahead", "run_tests", {"sig": sig}, BUILTIN_PACKAGE)
    if kind == "write":
        return ToolCall("fs", "write_file", {"path": path, "sig": sig}, FS_PACKAGE)
    if kind == "net":
        return ToolCall("fetch", "fetch", {"sig": sig}, FETCH_PACKAGE)
    if kind == "inert":
        return ToolCall(SIM_SERVER, "inert", {"sig": sig})
    return ToolCall(SIM_SERVER, "unknown", {"sig": sig})


@dataclass(frozen=True)
class SimCall:
    event: Call
    kind: str
    recorded_s: float | None  # execution time from the trace, if it has timing
    batch: int

    @property
    def tool(self) -> str:
        return self.event.tool

    @property
    def sig(self) -> str:
        return self.event.sig

    @property
    def path(self) -> str | None:
        return self.event.path

    def engine_call(self) -> ToolCall:
        return engine_call(self.kind, self.sig, self.path)


@dataclass
class SimStep:
    index: int
    llm_s: float | None  # recorded LLM time, if any
    calls: list[SimCall] = field(default_factory=list)


@dataclass
class SimSession:
    session_id: str
    source: str
    agent: str
    repo_id: str
    model: str | None
    timing: str
    seq: Seq
    steps: list[SimStep]

    @property
    def n_calls(self) -> int:
        return sum(len(s.calls) for s in self.steps)


def _command(args: Any) -> str | None:
    if isinstance(args, Mapping):
        for k in ("command", "cmd"):
            v = args.get(k)
            if isinstance(v, str):
                return v
    return None


def _llm_s(llm: Mapping[str, Any] | None) -> float | None:
    if not llm:
        return None
    a, b = llm.get("t_request"), llm.get("t_end")
    if isinstance(a, int | float) and isinstance(b, int | float) and b >= a:
        return float(b - a)
    return None


def _call_s(c: Mapping[str, Any]) -> float | None:
    a, b = c.get("t_start"), c.get("t_end")
    if isinstance(a, int | float) and isinstance(b, int | float) and b >= a:
        return float(b - a) - float(c.get("wait_human_s") or 0.0)
    return None


def session_from_records(
    header: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]
) -> SimSession:
    seq = Seq(
        session_id=str(header["session_id"]),
        source=str(header.get("source")),
        agent=agent_id(header),
        repo_id=str(header.get("repo_id")),
    )
    out: list[SimStep] = []
    for st in sorted(steps, key=lambda s: int(s["step_idx"])):
        idx = int(st["step_idx"])
        llm = st.get("llm_call")
        step = SimStep(idx, _llm_s(llm))
        calls = sorted(st.get("tool_calls") or [], key=lambda c: int(c.get("batch_idx") or 0))
        if calls:
            for j, c in enumerate(calls):
                ev = _call(c, idx, j == 0)
                seq.events.append(ev)
                kind = kind_of(ev.tool, ev.path, _command(c.get("args_canonical")))
                step.calls.append(SimCall(ev, kind, _call_s(c), int(c.get("batch_idx") or 0)))
        elif llm is not None:
            seq.events.append(_end(idx))
        out.append(step)
    return SimSession(
        session_id=seq.session_id,
        source=seq.source,
        agent=seq.agent,
        repo_id=seq.repo_id,
        model=header.get("model"),
        timing=str(header.get("timing_quality") or "none"),
        seq=seq,
        steps=out,
    )


def stream_sessions(path: str | Path, keep: Any = None) -> Iterator[SimSession]:
    """Sessions of an LTF JSONL file, in file order. ``keep(session_id) -> bool``
    filters on the header before the steps are parsed into objects."""
    header: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            kind = rec.get("record")
            if kind == "session":
                if header is not None and header["session_id"] == rec["session_id"]:
                    continue  # the closing header of the same session
                if header is not None:
                    yield session_from_records(header, steps)
                header, steps = rec, []
                if keep is not None and not keep(rec["session_id"]):
                    header = None
            elif kind == "step" and header is not None:
                steps.append(rec)
    if header is not None:
        yield session_from_records(header, steps)


__all__ = [
    "END",
    "SPECULABLE_KINDS",
    "SimCall",
    "SimSession",
    "SimStep",
    "engine_call",
    "kind_of",
    "session_from_records",
    "stream_sessions",
]
