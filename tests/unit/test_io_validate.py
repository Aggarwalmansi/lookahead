from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lookahead.ltf.io import LTFReadError, read_sessions, write_sessions
from lookahead.ltf.schema import Step, TimingQuality
from lookahead.ltf.validate import validate_file
from tests.unit.test_schema import session, tc


def write_lines(p: Path, lines: list[object]) -> Path:
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return p


HEADER = {
    "record": "session",
    "session_id": "s1",
    "source": "simulated",
    "agent": "a",
    "repo_id": "r",
    "timing_quality": "none",
}


def test_read_errors_have_line_numbers(tmp_path: Path) -> None:
    p = tmp_path / "bad.jsonl"
    p.write_text(json.dumps(HEADER) + "\n{not json\n", encoding="utf-8")
    with pytest.raises(LTFReadError) as ei:
        read_sessions(p)
    assert ei.value.lineno == 2

    write_lines(p, [{"record": "step", "session_id": "nope", "step_idx": 0}])
    with pytest.raises(LTFReadError, match="before its session header"):
        read_sessions(p)

    write_lines(p, [{"record": "weird"}])
    with pytest.raises(LTFReadError, match="unknown record type"):
        read_sessions(p)

    write_lines(p, [[1, 2]])
    with pytest.raises(LTFReadError, match="'record' field"):
        read_sessions(p)

    write_lines(p, [{"record": "session"}])
    with pytest.raises(LTFReadError, match="without session_id"):
        read_sessions(p)

    write_lines(p, [{**HEADER, "source": "nope"}])
    with pytest.raises(LTFReadError):
        read_sessions(p)

    write_lines(p, [HEADER, {"record": "step", "session_id": "s1", "step_idx": 3}])
    with pytest.raises(LTFReadError, match="session s1"):
        read_sessions(p)


def test_blank_lines_ignored_and_header_replaced(tmp_path: Path) -> None:
    p = tmp_path / "t.jsonl"
    p.write_text(
        json.dumps(HEADER) + "\n\n" + json.dumps({**HEADER, "outcome": "resolved"}) + "\n",
        encoding="utf-8",
    )
    (s,) = read_sessions(p)
    assert s.outcome.value == "resolved"


def test_validate_reports_semantic_errors(tmp_path: Path) -> None:
    bad_key = tc("c1", args_key="0" * 64)
    out_of_order = [tc("c2", batch_idx=1), tc("c3", batch_idx=0)]
    timed_on_none = tc("c4", t_start=1.0, t_end=2.0)
    s = session(steps=[Step(step_idx=0, tool_calls=[bad_key, *out_of_order, timed_on_none])])
    s2 = session(session_id="s2", timing_quality=TimingQuality.APPROXIMATE)
    p = tmp_path / "t.jsonl"
    write_sessions(p, [s, s2])
    rep = validate_file(p)
    assert not rep.ok
    text = "\n".join(rep.errors)
    assert "args_key mismatch" in text
    assert "batch_idx out of order" in text
    assert "timestamps on timing_quality=none" in text
    assert "timed session without started_at" in text
    assert json.loads(rep.to_json())["ok"] is False


def test_validate_llm_timestamps_on_untimed(tmp_path: Path) -> None:
    from lookahead.ltf.schema import LLMCall

    s = session(steps=[Step(step_idx=0, llm_call=LLMCall(step_idx=0, t_request=0.0))])
    p = tmp_path / "t.jsonl"
    write_sessions(p, [s])
    assert not validate_file(p).ok


def test_validate_ok_and_missing_file(tmp_path: Path) -> None:
    s = session(
        timing_quality=TimingQuality.EXACT,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        steps=[Step(step_idx=0, tool_calls=[tc(t_start=0.5, t_end=1.0)])],
    )
    p = tmp_path / "t.jsonl"
    write_sessions(p, [s])
    rep = validate_file(p)
    assert rep.ok
    assert (rep.sessions, rep.steps, rep.tool_calls) == (1, 1, 1)
    missing = validate_file(tmp_path / "missing.jsonl")
    assert not missing.ok
