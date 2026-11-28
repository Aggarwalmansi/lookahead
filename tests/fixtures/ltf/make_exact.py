"""Build ``exact.ltf.jsonl``: exact-timing LTF sessions for the profiler tests.

No real data. Sessions ``seq``, ``par`` and ``overlap`` are hand-built
timelines whose decomposition is worked out by hand in
``tests/unit/test_decompose.py``. ``child`` is a subagent of ``par``.
``merged`` is the synthetic Claude Code log merged with a hook spool that
covers every call, so it goes through the real ingest + merge path and comes
out ``timing_quality = exact``.

Run: ``uv run python tests/fixtures/ltf/make_exact.py``
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lookahead.ingest.claude_code_hooks import merge_spool
from lookahead.ingest.claude_code_logs import ingest_dir
from lookahead.ltf.canonical import args_key, make_repo_id
from lookahead.ltf.io import write_sessions
from lookahead.ltf.schema import (
    CanonicalTool,
    Effect,
    Event,
    EventKind,
    LLMCall,
    Session,
    Source,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)

HERE = Path(__file__).resolve().parent
OUT = HERE / "exact.ltf.jsonl"
SYN_ROOT = HERE.parent / "claude_code" / "synthetic"
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def llm(i: int, a: float, b: float, stop: str = "tool_use") -> LLMCall:
    return LLMCall(
        step_idx=i,
        t_request=a,
        t_end=b,
        input_tokens=100,
        cache_read_tokens=900,
        cache_write_tokens=50,
        output_tokens=20,
        stop_reason=stop,
    )


def call(
    cid: str,
    i: int,
    tool: CanonicalTool,
    start: float | None,
    end: float | None,
    *,
    batch: int = 0,
    issue: float | None = None,
    wait: float = 0.0,
    path: str = "a.py",
    effect: Effect = Effect.LOCAL_READ,
) -> ToolCall:
    args = {"path": path}
    return ToolCall(
        call_id=cid,
        step_idx=i,
        batch_idx=batch,
        tool_raw=tool.value,
        tool=tool,
        args_canonical=args,
        args_key=args_key(tool.value, args),
        effect=effect,
        t_issue=start if issue is None else issue,
        t_start=start,
        t_end=end,
        wait_human_s=wait,
        status=ToolStatus.OK,
        output_bytes=10,
    )


def session(sid: str, wall: float, steps: list[Step], events: list[Event], **kw: Any) -> Session:
    return Session(
        session_id=sid,
        source=Source.CLAUDE_CODE_HOOK,
        agent="claude-code",
        model="fixture-model",
        repo_id=make_repo_id("fixture-repo"),
        started_at=T0,
        ended_at=T0 + timedelta(seconds=wall),
        timing_quality=TimingQuality.EXACT,
        steps=steps,
        events=events,
        **kw,
    )


def prompt(t: float) -> Event:
    return Event(kind=EventKind.USER_PROMPT, t=t, data={"bytes": 5})


T = CanonicalTool
SEQ = session(
    "seq",
    20.0,
    [
        Step(step_idx=0, llm_call=llm(0, 1.0, 4.0), tool_calls=[call("s1", 0, T.READ_FILE, 4, 6)]),
        Step(
            step_idx=1,
            llm_call=llm(1, 6.2, 9.0),
            tool_calls=[call("s2", 1, T.RUN_TESTS, 9.5, 14.0, issue=9.0, effect=Effect.UNKNOWN)],
        ),
        Step(step_idx=2, llm_call=llm(2, 14.0, 15.0, "end_turn")),
    ],
    [prompt(1.0)],
)

PAR = session(
    "par",
    12.0,
    [
        Step(
            step_idx=0,
            llm_call=llm(0, 0.0, 2.0),
            tool_calls=[
                call("p1", 0, T.READ_FILE, 2.0, 5.0, path="a.py"),
                call("p2", 0, T.SEARCH_TEXT, 2.5, 4.0, path="src"),
                call(
                    "p3",
                    0,
                    T.EDIT_FILE,
                    7.0,
                    8.0,
                    batch=1,
                    issue=5.0,
                    wait=1.5,
                    effect=Effect.LOCAL_WRITE,
                ),
            ],
        ),
        Step(step_idx=1, llm_call=llm(1, 8.0, 10.0, "end_turn")),
    ],
    [
        prompt(0.0),
        Event(kind=EventKind.PERMISSION_REQUEST, t=5.5, call_id="p3"),
    ],
)

OVERLAP = session(
    "overlap",
    10.0,
    [
        Step(
            step_idx=0,
            llm_call=llm(0, 0.0, 4.0),
            tool_calls=[
                call("o1", 0, T.READ_FILE, 3.0, 6.0),
                call("o2", 0, T.READ_FILE, 4.0, None),  # result never seen
            ],
        ),
        Step(step_idx=1, llm_call=llm(1, 6.0, 7.0)),
    ],
    [],
)

CHILD = session(
    "child",
    3.0,
    [Step(step_idx=0, llm_call=llm(0, 0.0, 1.0), tool_calls=[call("c1", 0, T.READ_FILE, 1, 2.5)])],
    [],
    parent_session_id="par",
    meta={"is_subagent": True},
)


def merged() -> Session:
    """Synthetic Claude Code log + a spool with Pre/Post for every call."""
    parent = ingest_dir(SYN_ROOT)[0].session
    sid = parent.meta["source_session_id"]
    assert parent.started_at is not None
    base = parent.started_at.timestamp()

    def ev(event: str, t: float, **kw: object) -> dict[str, object]:
        return {"v": 1, "event": event, "wall_ns": int((base + t) * 1e9), "session_id": sid, **kw}

    spool: list[dict[str, object]] = [ev("SessionStart", -0.5), ev("SessionEnd", 60.0)]
    for c in parent.tool_calls():
        assert c.t_issue is not None
        end = c.t_end if c.t_end is not None else c.t_issue + 0.5
        spool += [
            ev("PreToolUse", c.t_issue, tool_name=c.tool_raw, tool_use_id=c.call_id),
            ev("PostToolUse", end, tool_name=c.tool_raw, tool_use_id=c.call_id),
        ]
    m = merge_spool(parent, spool)
    assert m.timing_quality == TimingQuality.EXACT, m.meta
    return m


def build() -> list[Session]:
    return [SEQ, PAR, OVERLAP, CHILD, merged()]


if __name__ == "__main__":
    if OUT.exists():
        OUT.unlink()
    write_sessions(OUT, build())
    print(f"wrote {OUT}")
