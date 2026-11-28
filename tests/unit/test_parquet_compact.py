from __future__ import annotations

from pathlib import Path

import pyarrow.parquet as pq

from lookahead.ingest.claude_code_logs import ingest_dir
from lookahead.ingest.dataset_common import DatasetIngestStats
from lookahead.ingest.open_swe_traces import SCAFFOLDS, parse_row
from lookahead.ltf.io import read_sessions, write_sessions
from lookahead.ltf.parquet import SESSION_COLUMNS, TOOL_CALL_COLUMNS, compact, session_rows
from tests.dataset_rows import open_swe_row

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "claude_code" / "projects"


def test_compact_matches_in_memory_rows(tmp_path: Path) -> None:
    sessions = [r.session for r in ingest_dir(FIX)]
    st = DatasetIngestStats()
    sessions += [parse_row(open_swe_row(sc, row=i), st) for i, sc in enumerate(SCAFFOLDS)]
    src = tmp_path / "all.jsonl"
    write_sessions(src, sessions)
    out = tmp_path / "pq"
    counts = compact(src, out, batch=7)
    want_s, want_c = session_rows(read_sessions(src))
    assert counts == {"sessions": len(want_s), "tool_calls": len(want_c)}
    got_s, got_c = [], []
    for d in sorted(out.iterdir()):
        got_s += pq.read_table(d / "sessions.parquet").to_pylist()
        got_c += pq.read_table(d / "tool_calls.parquet").to_pylist()
    key = lambda r: (r["session_id"], r.get("call_id") or "")  # noqa: E731
    assert sorted(got_s, key=key) == sorted(want_s, key=key)
    assert sorted(got_c, key=key) == sorted(want_c, key=key)
    assert tuple(pq.read_schema(next(out.iterdir()) / "tool_calls.parquet").names) == (
        TOOL_CALL_COLUMNS
    )
    assert {d.name for d in out.iterdir()} == {"claude_code_log", "open_swe_traces"}
    assert tuple(pq.read_schema(out / "open_swe_traces" / "sessions.parquet").names) == (
        SESSION_COLUMNS
    )


def test_compact_session_without_calls(tmp_path: Path) -> None:
    st = DatasetIngestStats()
    s = parse_row(open_swe_row("claudecode", messages=[]), st)
    src = tmp_path / "a.jsonl"
    write_sessions(src, [s])
    assert compact(src, tmp_path / "pq") == {"sessions": 1, "tool_calls": 0}
    assert pq.read_table(tmp_path / "pq" / "open_swe_traces" / "tool_calls.parquet").num_rows == 0
