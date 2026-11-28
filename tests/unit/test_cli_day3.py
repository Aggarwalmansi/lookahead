from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from lookahead.ingest.open_swe_traces import SCAFFOLDS
from lookahead.ui.cli import app
from tests.dataset_rows import nebius_row, open_swe_row, write_parquet

runner = CliRunner()


def test_dataset_ingest_splits_compact(tmp_path: Path) -> None:
    write_parquet(
        [nebius_row(instance_id=f"o__r{i}-{i}", row=i) for i in range(6)],
        tmp_path / "raw" / "nebius" / "a.parquet",
    )
    write_parquet(
        [open_swe_row(sc, repo=f"o/x{i}", row=i) for i, sc in enumerate(SCAFFOLDS)],
        tmp_path / "raw" / "open_swe" / "b.parquet",
    )
    n_out, o_out = tmp_path / "n.jsonl", tmp_path / "o.jsonl"
    stats = tmp_path / "stats.json"
    r = runner.invoke(
        app,
        [
            "ingest",
            "nebius",
            "--raw",
            str(tmp_path / "raw" / "nebius"),
            "--out",
            str(n_out),
            "--stats",
            str(stats),
        ],
    )
    assert r.exit_code == 0, r.output
    assert "6 sessions (0 rows failed)" in r.output
    assert stats.exists()
    r = runner.invoke(
        app,
        ["ingest", "open-swe", "--raw", str(tmp_path / "raw" / "open_swe"), "--out", str(o_out)],
    )
    assert r.exit_code == 0, r.output
    assert "5 sessions" in r.output
    sp = tmp_path / "splits"
    r = runner.invoke(app, ["splits", "make", str(n_out), str(o_out), "--out", str(sp)])
    assert r.exit_code == 0, r.output
    assert "11 repos, 11 sessions" in r.output
    r = runner.invoke(app, ["splits", "check", str(n_out), str(o_out), "--splits", str(sp)])
    assert r.exit_code == 0, r.output
    assert r.output.startswith("OK")
    r = runner.invoke(app, ["ltf", "compact", str(o_out), "--out", str(tmp_path / "pq")])
    assert r.exit_code == 0, r.output
    assert "5 sessions" in r.output


def test_splits_check_fails_on_unassigned(tmp_path: Path) -> None:
    write_parquet([nebius_row(instance_id="a__b-1")], tmp_path / "raw" / "x.parquet")
    write_parquet([nebius_row(instance_id="c__d-1")], tmp_path / "raw2" / "x.parquet")
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    runner.invoke(app, ["ingest", "nebius", "--raw", str(tmp_path / "raw"), "--out", str(a)])
    runner.invoke(app, ["ingest", "nebius", "--raw", str(tmp_path / "raw2"), "--out", str(b)])
    runner.invoke(app, ["splits", "make", str(a), "--out", str(tmp_path / "sp")])
    r = runner.invoke(app, ["splits", "check", str(a), str(b), "--splits", str(tmp_path / "sp")])
    assert r.exit_code == 1
    assert "FAIL" in r.output


def test_ingest_without_raw_files(tmp_path: Path) -> None:
    r = runner.invoke(app, ["ingest", "nebius", "--raw", str(tmp_path / "nothing")])
    assert r.exit_code == 2
    assert "download_datasets.py" in r.output
