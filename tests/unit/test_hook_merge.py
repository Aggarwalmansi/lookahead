"""Spool merger: hook events + session log -> exact timing (PRD 5.2)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lookahead.ingest.claude_code_hooks import merge_spool, read_spool
from lookahead.ingest.claude_code_logs import ingest_dir, parse_file
from lookahead.ingest.hook_entry import input_hash
from lookahead.ltf.io import write_sessions
from lookahead.ltf.schema import EventKind, Source, TimingQuality, ToolStatus
from lookahead.ltf.validate import validate_file

FIX = Path(__file__).resolve().parents[1] / "fixtures"
SYN_ROOT = FIX / "claude_code" / "synthetic"
SYN = SYN_ROOT / "-work-repo" / "11111111-2222-4333-8444-555555555555.jsonl"
SID = "11111111-2222-4333-8444-555555555555"
T0 = 1767261600  # 2026-01-01T10:00:00Z


def ev(event: str, t: float, **kw: object) -> dict:
    return {
        "v": 1,
        "event": event,
        "wall_ns": int((T0 + t) * 1e9),
        "mono_ns": 0,
        "session_id": SID,
        **kw,
    }


SPOOL = [
    ev("SessionStart", -0.5, source="startup"),
    ev("PreToolUse", 2.55, tool_name="Read", tool_use_id="tu_1"),
    ev("PostToolUse", 2.95, tool_name="Read", tool_use_id="tu_1", duration_ms=300),
    ev("PreToolUse", 5.1, tool_name="Bash", tool_use_id="tu_3"),
    ev("PostToolUseFailure", 8.9, tool_name="Bash", tool_use_id="tu_3"),
    ev(
        "PreToolUse",
        12.1,
        tool_name="Bash",
        tool_use_id="tu_5",
        tool_input_hash=input_hash({"command": "sleep 100"}),
    ),
    ev(
        "PermissionRequest",
        12.2,
        tool_name="Bash",
        tool_input_hash=input_hash({"command": "sleep 100"}),
    ),
    ev(
        "PostToolUseFailure",
        19.9,
        tool_name="Bash",
        tool_use_id="tu_5",
        is_interrupt=True,
        duration_ms=2000,
    ),
    ev("SessionEnd", 60.0, reason="other"),
    {**ev("PreToolUse", 1.0, tool_name="Read", tool_use_id="tu_1"), "session_id": "other"},
]


def test_read_spool_filters_session(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / f"{SID}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in SPOOL[:-1]) + "\n{bad json\n"
    )
    (spool / "other.jsonl").write_text(json.dumps(SPOOL[-1]) + "\n")
    recs = read_spool(spool, SID)
    assert len(recs) == len(SPOOL) - 1
    assert read_spool(tmp_path / "missing", SID) == []


def test_merge_exact_tool_timing() -> None:
    s = parse_file(SYN, SYN_ROOT).session
    m = merge_spool(s, SPOOL)
    calls = {c.call_id: c for c in m.tool_calls()}
    read = calls["tu_1"]
    assert (read.t_issue, read.t_start, read.t_end) == pytest.approx((2.55, 2.65, 2.95))
    assert read.wait_human_s == 0.0
    bash = calls["tu_3"]
    assert (bash.t_issue, bash.t_start, bash.t_end) == pytest.approx((5.1, 5.1, 8.9))
    sleep = calls["tu_5"]
    assert sleep.t_start == pytest.approx(17.9)
    assert sleep.wait_human_s == pytest.approx(5.7)
    assert sleep.status == ToolStatus.CANCELLED
    # Unmatched calls keep log timing.
    assert calls["tu_2"].t_end == pytest.approx(3.1)
    assert m.source == Source.CLAUDE_CODE_HOOK
    assert m.timing_quality == TimingQuality.APPROXIMATE  # not every call has hooks
    assert m.meta["hook_merge"] == {"calls": 7, "matched": 3, "spool_events": 9}
    kinds = [e.kind for e in m.events]
    assert EventKind.PERMISSION_REQUEST in kinds
    assert EventKind.SESSION_START in kinds
    assert EventKind.SESSION_END in kinds
    perm = next(e for e in m.events if e.kind == EventKind.PERMISSION_REQUEST)
    assert perm.call_id == "tu_5"
    assert perm.t == pytest.approx(12.2)
    # Input unchanged.
    assert s.source == Source.CLAUDE_CODE_LOG


def test_merge_all_matched_is_exact(tmp_path: Path) -> None:
    child = ingest_dir(SYN_ROOT)[1].session
    spool = [
        ev("PreToolUse", 33.2, tool_name="Read", tool_use_id="tus_1"),
        ev("PostToolUse", 33.6, tool_name="Read", tool_use_id="tus_1"),
    ]
    m = merge_spool(child, spool)
    assert m.timing_quality == TimingQuality.EXACT
    (c,) = m.tool_calls()
    # Child session times are relative to its own start (31.5 s into the parent).
    assert (c.t_issue, c.t_end) == pytest.approx((33.2 - 31.5, 33.6 - 31.5))
    out = tmp_path / "m.jsonl"
    write_sessions(out, [m])
    assert validate_file(out).ok


def test_merge_without_spool_is_identity() -> None:
    s = parse_file(SYN, SYN_ROOT).session
    assert merge_spool(s, []) == s


def test_merge_keeps_interval_order_under_skew() -> None:
    """Hook Post before Pre (clock skew / reordering) must not break invariants."""
    s = parse_file(SYN, SYN_ROOT).session
    spool = [
        ev("PreToolUse", 3.0, tool_name="Read", tool_use_id="tu_1"),
        ev("PostToolUse", 2.9, tool_name="Read", tool_use_id="tu_1", duration_ms=50000),
    ]
    c = next(c for c in merge_spool(s, spool).tool_calls() if c.call_id == "tu_1")
    assert c.t_issue is not None
    assert c.t_start is not None
    assert c.t_end is not None
    assert c.t_issue <= c.t_start <= c.t_end
