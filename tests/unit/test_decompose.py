"""Time decomposition (PRD 6.1): hand-built timelines and the exact fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from lookahead.ingest.claude_code_logs import ingest_dir
from lookahead.ltf.io import read_sessions
from lookahead.ltf.schema import Session, TimingQuality
from lookahead.profile.decompose import (
    INVARIANT_TOL_S,
    Interval,
    Kind,
    decompose,
    session_intervals,
    sweep,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures"
EXACT = FIX / "ltf" / "exact.ltf.jsonl"


def exact_sessions() -> dict[str, Session]:
    return {s.session_id: s for s in read_sessions(EXACT)}


def test_fixture_file_is_current() -> None:
    """The committed fixture matches its generator."""
    from tests.fixtures.ltf.make_exact import build

    assert [s.session_id for s in build()] == list(exact_sessions())
    for a, b in zip(build(), exact_sessions().values(), strict=True):
        assert a == b


def merged_session() -> Session:
    return next(x for x in exact_sessions().values() if x.session_id not in HAND)


HAND = {"seq", "par", "overlap", "child"}


def test_every_exact_fixture_is_exact() -> None:
    assert {s.timing_quality for s in exact_sessions().values()} == {TimingQuality.EXACT}


@pytest.mark.parametrize("sid", ["seq", "par", "overlap", "child", None])
def test_decomposition_invariant_on_exact_fixtures(sid: str | None) -> None:
    """Day 4 acceptance: components sum to T_wall within 1 ms on exact sessions."""
    s = exact_sessions()[sid] if sid else merged_session()  # None: real ingest + merge path
    d = decompose(s)
    assert d is not None
    assert abs(d.components_sum() - d.wall_s) <= INVARIANT_TOL_S
    assert d.wall_s > 0
    for v in (d.llm_s, d.tool_stall_s, d.human_prompt_s, d.human_permission_s, d.overhead_s):
        assert v >= 0


def test_seq_by_hand() -> None:
    d = decompose(exact_sessions()["seq"])
    assert d is not None
    assert d.wall_s == pytest.approx(20.0)
    assert d.llm_s == pytest.approx(3.0 + 2.8 + 1.0)
    assert d.tool_stall_s == pytest.approx(2.0 + 4.5)
    assert d.human_prompt_s == pytest.approx(1.0 + 5.0)  # before first prompt + idle tail
    assert d.human_permission_s == 0
    assert d.overhead_s == pytest.approx(0.2 + 0.5)
    assert d.overhead_frac == pytest.approx(0.7 / 20)


def test_par_parallel_union_and_permission() -> None:
    d = decompose(exact_sessions()["par"])
    assert d is not None
    assert d.wall_s == pytest.approx(12.0)
    assert d.llm_s == pytest.approx(4.0)
    assert d.tool_stall_s == pytest.approx(3.0 + 1.0)  # [2,5] counted once, not 3 + 1.5
    assert d.human_permission_s == pytest.approx(1.5)
    assert d.human_prompt_s == pytest.approx(2.0)
    assert d.human_s == pytest.approx(3.5)
    assert d.overhead_s == pytest.approx(0.5)


def test_overlap_llm_has_priority_and_missing_counted() -> None:
    d = decompose(exact_sessions()["overlap"])
    assert d is not None
    assert d.llm_s == pytest.approx(5.0)
    assert d.tool_stall_s == pytest.approx(2.0)  # tool [3,6] minus LLM [0,4]
    assert d.human_s == 0  # never reached end_turn, so the tail is overhead
    assert d.overhead_s == pytest.approx(3.0)
    assert d.missing_tool == 1
    assert d.missing_llm == 0


def test_sweep_priorities() -> None:
    ivs = [
        Interval(0, 10, Kind.HUMAN_PROMPT),
        Interval(1, 9, Kind.HUMAN_PERMISSION),
        Interval(2, 8, Kind.TOOL),
        Interval(3, 7, Kind.LLM),
        Interval(3, 7, Kind.LLM),  # duplicates count once
    ]
    got = sweep(ivs, -1.0, 11.0)
    assert got[Kind.LLM] == pytest.approx(4)
    assert got[Kind.TOOL] == pytest.approx(2)
    assert got[Kind.HUMAN_PERMISSION] == pytest.approx(2)
    assert got[Kind.HUMAN_PROMPT] == pytest.approx(2)
    assert got[None] == pytest.approx(2)
    assert sum(got.values()) == pytest.approx(12)


def test_sweep_clips_to_window_and_ignores_empty() -> None:
    got = sweep([Interval(-5, 5, Kind.TOOL), Interval(3, 3, Kind.LLM)], 0.0, 4.0)
    assert got[Kind.TOOL] == pytest.approx(4)
    assert got[Kind.LLM] == 0
    assert sweep([], 0.0, 0.0)[None] == 0


def test_window_extends_to_hook_events_outside_log_span() -> None:
    """Hook SessionStart/End can fall outside the log's first/last timestamp."""
    tl = session_intervals(merged_session())
    assert tl.t0 == pytest.approx(-0.5)
    assert tl.t1 == pytest.approx(60.0)


def test_untimed_session_is_skipped() -> None:
    s = exact_sessions()["seq"].model_copy(
        update={"timing_quality": TimingQuality.NONE, "started_at": None, "ended_at": None}
    )
    assert decompose(s) is not None  # relative times still present
    bare = s.model_copy(update={"steps": [], "events": []})
    assert decompose(bare) is None


def test_approximate_real_fixtures_hold_invariant() -> None:
    """Invariant also holds on the redacted real (approximate) logs."""
    results = ingest_dir(FIX / "claude_code" / "projects")
    assert len(results) == 3
    for r in results:
        d = decompose(r.session)
        assert d is not None
        assert abs(d.components_sum() - d.wall_s) <= INVARIANT_TOL_S
        assert d.timing_quality == TimingQuality.APPROXIMATE


def test_synthetic_log_prompt_gap_is_human() -> None:
    parent = ingest_dir(FIX / "claude_code" / "synthetic")[0].session
    d = decompose(parent)
    assert d is not None
    # tu_5 ends at 20.0, compaction at 21.0, next user prompt at 30.0
    assert d.human_prompt_s == pytest.approx(10.0)
    assert d.to_json()["session_id"] == parent.session_id
