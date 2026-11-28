from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from lookahead.ltf.canonical import args_key
from lookahead.ltf.schema import (
    CanonicalTool,
    LLMCall,
    Session,
    Source,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)


def tc(call_id: str = "c1", step_idx: int = 0, **kw: object) -> ToolCall:
    args = {"file_path": "a.py"}
    base: dict[str, object] = {
        "call_id": call_id,
        "step_idx": step_idx,
        "tool_raw": "Read",
        "tool": CanonicalTool.READ_FILE,
        "args_canonical": args,
        "args_key": args_key("read_file", args),
        "status": ToolStatus.OK,
    }
    base.update(kw)
    return ToolCall.model_validate(base)


def session(**kw: object) -> Session:
    base: dict[str, object] = {
        "session_id": "s1",
        "source": Source.SIMULATED,
        "agent": "test",
        "repo_id": "repo_x",
        "timing_quality": TimingQuality.NONE,
    }
    base.update(kw)
    return Session.model_validate(base)


def test_minimal_session() -> None:
    s = session()
    assert s.ltf_version == "1.0"
    assert s.steps == []
    assert s.tool_calls() == []


def test_datetimes_normalised_to_utc_and_must_be_aware() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    s = session(started_at=datetime(2026, 1, 1, 12, 0, tzinfo=ist))
    assert s.started_at is not None
    assert s.started_at.tzinfo == UTC
    assert s.started_at.hour == 6
    with pytest.raises(ValidationError):
        session(started_at=datetime(2026, 1, 1))
    with pytest.raises(ValidationError):
        session(
            started_at=datetime(2026, 1, 2, tzinfo=UTC), ended_at=datetime(2026, 1, 1, tzinfo=UTC)
        )


def test_steps_must_be_contiguous_and_consistent() -> None:
    with pytest.raises(ValidationError):
        session(steps=[Step(step_idx=1)])
    with pytest.raises(ValidationError):
        Step(step_idx=0, tool_calls=[tc(step_idx=1)])
    with pytest.raises(ValidationError):
        Step(step_idx=0, llm_call=LLMCall(step_idx=2))
    with pytest.raises(ValidationError):
        session(steps=[Step(step_idx=0, tool_calls=[tc("a"), tc("a")])])


def test_rejects_bad_values() -> None:
    with pytest.raises(ValidationError):
        tc(t_start=2.0, t_end=1.0)
    with pytest.raises(ValidationError):
        tc(args_key="nothex")
    with pytest.raises(ValidationError):
        tc(output_bytes=-1)
    with pytest.raises(ValidationError):
        tc(t_start=float("nan"))
    with pytest.raises(ValidationError):
        tc(unexpected_field=1)
    with pytest.raises(ValidationError):
        LLMCall(step_idx=0, t_request=5.0, t_end=1.0)
    with pytest.raises(ValidationError):
        session(ltf_version="2.0")


def test_header_excludes_steps() -> None:
    s = session(steps=[Step(step_idx=0, tool_calls=[tc()])])
    h = s.header()
    assert h.session_id == "s1"
    assert not hasattr(h, "steps")
    assert len(s.tool_calls()) == 1
