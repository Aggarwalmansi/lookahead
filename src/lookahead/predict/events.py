"""Call sequences for the predictor (PRD 8.1), read straight from LTF JSONL.

Each session becomes a list of :class:`Call` s in issue order, with an
``<end>`` marker for every step whose model call emitted no tool call (the
turn ended). **Prediction points** are the first event of each step: the
predictor runs after the previous step's results are back, so its history
is every event of earlier steps, outputs included. Calls issued in the same
batch as the first one are history afterwards but not targets, and a
candidate that matches *any* call of the step counts as a hit (its order
inside a parallel batch is arbitrary).

**Call signature.** ``sig`` identifies a call exactly like ``args_key``
does (same tool, same canonical arguments), except that every path argument
is replaced by its 16-hex ``short_hash``. Output path mentions are stored
the same way at ingest (``paths_mentioned_hashes``), so a candidate built
from a mention ("read the file the traceback named") has a signature that
can equal a real call's. No path or content text is needed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lookahead.ltf.canonical import PATH_FIELDS, dumps_canonical, short_hash
from lookahead.ltf.schema import CanonicalTool

END = "<end>"
BOS = "<s>"
#: Classes of the tool-name models: the canonical vocabulary plus END.
CLASSES: tuple[str, ...] = (*[t.value for t in CanonicalTool], END)
CLASS_INDEX: dict[str, int] = {c: i for i, c in enumerate(CLASSES)}
#: Argument keys that select a region of a file; mention candidates are also
#: generated without them (``read the whole file``).
REGION_FIELDS = frozenset({"line", "offset", "limit", "view_range", "range", "start_line"})
MAX_MENTIONS = 32
#: Event codes for the sequence models (M3, M4): ``2 * tool + (status != ok)``,
#: plus one begin-of-session code.
N_EVENT_CODES = 2 * len(CLASSES)
BOS_EVENT = N_EVENT_CODES


@dataclass(slots=True)
class Call:
    tool: str
    tool_raw: str
    sig: str
    args: dict[str, Any]  # canonical args with path values hashed (template for candidates)
    path: str | None  # hash of the primary path argument
    status: str
    test_failed: bool
    has_traceback: bool
    mentions: tuple[str, ...]
    step: int
    first_in_step: bool

    @property
    def is_end(self) -> bool:
        return self.tool == END

    @property
    def code(self) -> int:
        """Event code: tool class and an error bit (M3/M4 input)."""
        return 2 * CLASS_INDEX[self.tool] + (self.status != "ok")


@dataclass(slots=True)
class Seq:
    session_id: str
    source: str
    agent: str  # agent id used as a feature: agent, plus scaffold when known
    repo_id: str
    events: list[Call] = field(default_factory=list)

    def targets(self) -> Iterator[tuple[int, list[Call]]]:
        """``(index of first event of a step, all events of that step)``."""
        i = 0
        n = len(self.events)
        while i < n:
            j = i + 1
            while j < n and not self.events[j].first_in_step:
                j += 1
            yield i, self.events[i:j]
            i = j


def hash_paths(args: Any) -> tuple[dict[str, Any], str | None]:
    """Top-level path fields replaced by their short hash; the primary path hash."""
    if not isinstance(args, dict):
        return {"_value": args}, None
    out: dict[str, Any] = {}
    primary: str | None = None
    for k in sorted(args):
        v = args[k]
        if k in PATH_FIELDS and isinstance(v, str):
            h = short_hash(v)
            out[k] = {"path": h}
            primary = primary or h
        else:
            out[k] = v
    return out, primary


def signature(tool_raw: str, hashed_args: Mapping[str, Any]) -> str:
    return short_hash(dumps_canonical({"t": tool_raw, "a": dict(hashed_args)}))


def with_path(template: Mapping[str, Any], path_hash: str, strip_region: bool) -> dict[str, Any]:
    """A copy of a call template pointed at another path (by hash)."""
    out = {k: v for k, v in template.items() if not (strip_region and k in REGION_FIELDS)}
    keys = [k for k, v in out.items() if isinstance(v, dict) and set(v) == {"path"}]
    if not keys:
        return out
    out[keys[0]] = {"path": path_hash}
    return out


def agent_id(header: Mapping[str, Any]) -> str:
    meta = header.get("meta") or {}
    scaffold = meta.get("scaffold") if isinstance(meta, dict) else None
    agent = str(header.get("agent") or "unknown")
    if not scaffold or str(scaffold).replace("-", "") in agent.replace("-", ""):
        return agent  # e.g. Open-SWE "claudecode" traces of agent "claude-code"
    return f"{agent}/{scaffold}"


def _call(c: Mapping[str, Any], step: int, first: bool) -> Call:
    args, path = hash_paths(c.get("args_canonical"))
    feats = c.get("output_features") or {}
    mentions = feats.get("paths_mentioned_hashes") or []
    return Call(
        tool=str(c["tool"]),
        tool_raw=str(c["tool_raw"]),
        sig=signature(str(c["tool_raw"]), args),
        args=args,
        path=path,
        status=str(c.get("status") or "ok"),
        test_failed=bool(feats.get("test_failed")),
        has_traceback=bool(feats.get("has_traceback")),
        mentions=tuple(str(m) for m in mentions[:MAX_MENTIONS]),
        step=step,
        first_in_step=first,
    )


def _end(step: int) -> Call:
    return Call(END, END, END, {}, None, "ok", False, False, (), step, True)


def seq_from_records(header: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]) -> Seq:
    seq = Seq(
        session_id=str(header["session_id"]),
        source=str(header.get("source")),
        agent=agent_id(header),
        repo_id=str(header.get("repo_id")),
    )
    for st in sorted(steps, key=lambda s: int(s["step_idx"])):
        idx = int(st["step_idx"])
        calls = sorted(st.get("tool_calls") or [], key=lambda c: int(c.get("batch_idx") or 0))
        if calls:
            for j, c in enumerate(calls):
                seq.events.append(_call(c, idx, j == 0))
        elif st.get("llm_call") is not None:
            seq.events.append(_end(idx))
    return seq


def stream_seqs(path: str | Path) -> Iterator[Seq]:
    """Sequences from an LTF file whose sessions are contiguous (as every
    Lookahead writer produces). Plain ``json`` parsing, no validation: run
    ``lookahead ltf validate`` on the file first."""
    header: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = []
    done: set[str] = set()
    with Path(path).open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            rec = json.loads(line)
            kind = rec.get("record")
            sid = rec.get("session_id")
            if kind == "session":
                if header is not None and sid == header["session_id"]:
                    header = rec  # header rewritten at session end
                    continue
                if header is not None:
                    done.add(header["session_id"])
                    yield seq_from_records(header, steps)
                if sid in done:
                    raise ValueError(f"{path}:{lineno}: session {sid} is not contiguous")
                header, steps = rec, []
            elif kind == "step":
                if header is None or sid != header["session_id"]:
                    raise ValueError(f"{path}:{lineno}: step outside its session block")
                steps.append(rec)
    if header is not None:
        yield seq_from_records(header, steps)
