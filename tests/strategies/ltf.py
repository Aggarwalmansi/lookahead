"""Hypothesis strategies generating valid LTF sessions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from hypothesis import strategies as st

from lookahead.ltf.canonical import args_key
from lookahead.ltf.schema import (
    CanonicalTool,
    Effect,
    Event,
    EventKind,
    LLMCall,
    Outcome,
    PromptSegment,
    SegmentKind,
    Session,
    Source,
    SpecInfo,
    SpecOutcome,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)

hex64 = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)
finite = st.floats(allow_nan=False, allow_infinity=False, min_value=-1e9, max_value=1e9)
nonneg = st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=1e9)
small_text = st.text(max_size=20)

json_scalars = st.none() | st.booleans() | st.integers(-(2**53), 2**53) | finite | small_text
json_values: st.SearchStrategy[Any] = st.recursive(
    json_scalars,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(small_text, inner, max_size=4),
    max_leaves=12,
)


@st.composite
def ordered_times(draw: st.DrawFn, n: int) -> list[float | None]:
    """``n`` optional times, non-decreasing among those present."""
    base = draw(finite)
    out: list[float | None] = []
    t = base
    for _ in range(n):
        t = t + draw(st.floats(min_value=0.0, max_value=1e3, allow_nan=False))
        out.append(t if draw(st.booleans()) else None)
    return out


@st.composite
def tool_calls(draw: st.DrawFn, step_idx: int, call_ids: set[str], timed: bool) -> ToolCall:
    tool = draw(st.sampled_from(list(CanonicalTool)))
    args = draw(json_values)
    cid = draw(st.text(min_size=1, max_size=12).filter(lambda c: c not in call_ids))
    call_ids.add(cid)
    t_issue, t_start, t_end = draw(ordered_times(3)) if timed else (None, None, None)
    return ToolCall(
        call_id=cid,
        step_idx=step_idx,
        batch_idx=0,
        tool_raw=draw(small_text),
        tool=tool,
        server=draw(st.sampled_from(["builtin", "github", "fs"])),
        args_canonical=args,
        args_key=args_key(tool.value, args),
        effect=draw(st.sampled_from(list(Effect))),
        t_issue=t_issue,
        t_start=t_start,
        t_end=t_end,
        wait_human_s=draw(nonneg),
        status=draw(st.sampled_from(list(ToolStatus))),
        output_bytes=draw(st.none() | st.integers(0, 10**9)),
        output_sha256=draw(st.none() | hex64),
        output_tokens_est=draw(st.none() | st.integers(0, 10**7)),
        output_features=draw(st.dictionaries(small_text, json_values, max_size=3)),
        spec=draw(
            st.none()
            | st.builds(
                SpecInfo,
                outcome=st.sampled_from(list(SpecOutcome)),
                predicted_p=st.none() | st.floats(0.0, 1.0),
                saved_s=st.none() | nonneg,
                wasted_cpu_s=st.none() | nonneg,
                squash_reason=st.none() | small_text,
            )
        ),
    )


@st.composite
def llm_calls(draw: st.DrawFn, step_idx: int, timed: bool) -> LLMCall:
    t_req, t_ft, t_end = draw(ordered_times(3)) if timed else (None, None, None)
    tok = st.none() | st.integers(0, 10**7)
    return LLMCall(
        step_idx=step_idx,
        t_request=t_req,
        t_first_token=t_ft,
        t_end=t_end,
        input_tokens=draw(tok),
        cache_read_tokens=draw(tok),
        cache_write_tokens=draw(tok),
        cache_write_1h_tokens=None,
        output_tokens=draw(tok),
        cost_usd=draw(st.none() | nonneg),
        pricing_version=draw(st.none() | small_text),
        model=draw(st.none() | small_text),
        prompt_segments=draw(
            st.lists(
                st.builds(
                    PromptSegment,
                    kind=st.sampled_from(list(SegmentKind)),
                    sha256=hex64,
                    tokens_est=st.none() | st.integers(0, 10**6),
                    bytes=st.none() | st.integers(0, 10**9),
                ),
                max_size=3,
            )
        ),
        stop_reason=draw(st.none() | st.sampled_from(["tool_use", "end_turn", "max_tokens"])),
    )


aware_datetimes = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from([UTC, timezone(timedelta(hours=5, minutes=30))]),
)


@st.composite
def sessions(draw: st.DrawFn) -> Session:
    tq = draw(st.sampled_from(list(TimingQuality)))
    timed = tq != TimingQuality.NONE
    n_steps = draw(st.integers(0, 5))
    call_ids: set[str] = set()
    steps = []
    for i in range(n_steps):
        n_calls = draw(st.integers(0, 3))
        steps.append(
            Step(
                step_idx=i,
                llm_call=draw(st.none() | llm_calls(i, timed)),
                tool_calls=[draw(tool_calls(i, call_ids, timed)) for _ in range(n_calls)],
            )
        )
    started = draw(aware_datetimes) if timed else draw(st.none() | aware_datetimes)
    ended = None
    if started is not None and draw(st.booleans()):
        ended = started + timedelta(seconds=draw(st.integers(0, 10**6)))
    return Session(
        session_id=draw(st.uuids()).hex,
        source=draw(st.sampled_from(list(Source))),
        agent=draw(st.sampled_from(["claude-code", "swe-agent", "openhands"])),
        agent_version=draw(st.none() | small_text),
        model=draw(st.none() | small_text),
        provider=draw(st.none() | small_text),
        repo_id=draw(small_text),
        task_id=draw(st.none() | small_text),
        parent_session_id=draw(st.none() | small_text),
        started_at=started,
        ended_at=ended,
        outcome=draw(st.sampled_from(list(Outcome))),
        timing_quality=tq,
        licence=draw(st.none() | st.sampled_from(["CC-BY-4.0", "MIT"])),
        meta=draw(st.dictionaries(small_text, json_values, max_size=3)),
        steps=steps,
        events=draw(
            st.lists(
                st.builds(
                    Event,
                    kind=st.sampled_from(list(EventKind)),
                    t=st.none() | finite,
                    call_id=st.none() | small_text,
                    data=st.dictionaries(small_text, json_values, max_size=2),
                ),
                max_size=4,
            )
        ),
    )
