"""`lookahead profile` and `lookahead report` (PRD 14.1, 14.2)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lookahead.ui.cli import app, encode_project, parse_since

FIX = Path(__file__).resolve().parents[1] / "fixtures"
runner = CliRunner()


def test_parse_since() -> None:
    assert parse_since("7d") == 7 * 86400
    assert parse_since("12h") == 12 * 3600
    assert parse_since("30m") == 1800
    assert parse_since("90") == 90
    with pytest.raises(ValueError, match="duration"):
        parse_since("soon")


def test_encode_project() -> None:
    assert encode_project(Path("/Users/me/my.repo")) == "-Users-me-my-repo"


def test_profile_fixture_projects(tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = runner.invoke(
        app,
        [
            "profile",
            "--projects-dir",
            str(FIX / "claude_code" / "projects"),
            "--spool-dir",
            str(tmp_path / "nospool"),
            "--out",
            str(out),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Amdahl" in res.output
    assert "lookahead hooks install" in res.output
    assert (out / "report.html").exists()
    data = json.loads((out / "profile.json").read_text())
    assert data["inputs"]["sessions"] == 3


def test_profile_ltf_input_and_json(tmp_path: Path) -> None:
    res = runner.invoke(
        app,
        [
            "profile",
            "--ltf",
            str(FIX / "ltf" / "exact.ltf.jsonl"),
            "--out",
            str(tmp_path),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["inputs"]["by_timing"] == {"exact": 5}


def test_profile_project_filter_and_since(tmp_path: Path) -> None:
    proj = tmp_path / "projects"
    shutil.copytree(FIX / "claude_code" / "projects", proj)
    res = runner.invoke(
        app,
        [
            "profile",
            "--projects-dir",
            str(proj),
            "--project",
            "/redacted/project/2",
            "--out",
            str(tmp_path / "o"),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["inputs"]["sessions"] == 1
    old = time.time() - 30 * 86400
    for f in proj.rglob("*.jsonl"):
        os.utime(f, (old, old))
    res = runner.invoke(
        app,
        ["profile", "--projects-dir", str(proj), "--since", "7d", "--out", str(tmp_path / "o2")],
    )
    assert res.exit_code == 0, res.output
    assert "No Claude Code sessions" in res.output


def test_report_regenerates_and_shares(tmp_path: Path) -> None:
    runner.invoke(
        app, ["profile", "--ltf", str(FIX / "ltf" / "exact.ltf.jsonl"), "--out", str(tmp_path)]
    )
    (tmp_path / "report.html").unlink()
    res = runner.invoke(app, ["report", "--from", str(tmp_path / "profile.json")])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "report.html").exists()
    res = runner.invoke(app, ["report", "--from", str(tmp_path / "profile.json"), "--share"])
    assert res.exit_code == 0
    assert "Amdahl" in res.output
    res = runner.invoke(app, ["report", "--from", str(tmp_path / "missing.json")])
    assert res.exit_code == 2


def test_first_run_under_60s_on_fixture(tmp_path: Path) -> None:
    """Day 4 acceptance: a fresh process profiles a fixture ~/.claude in < 60 s."""
    home = tmp_path / "claude"
    shutil.copytree(FIX / "claude_code" / "projects", home / "projects")
    env = {
        **os.environ,
        "CLAUDE_CONFIG_DIR": str(home),
        "LOOKAHEAD_HOME": str(tmp_path / "lookahead"),
    }
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "lookahead.ui.cli", "profile"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    elapsed = time.monotonic() - t0
    assert proc.returncode == 0, proc.stderr
    assert elapsed < 60, elapsed
    assert (tmp_path / "lookahead" / "report.html").exists()


def test_cache_audit_cli() -> None:
    args = ["cache", "audit", "--projects-dir", str(FIX / "claude_code" / "projects")]
    res = runner.invoke(app, args)
    assert res.exit_code == 0, res.output
    assert "cache hit rate" in res.stdout
    res = runner.invoke(app, [*args, "--json"])
    data = json.loads(res.stdout)
    assert data["calls"] > 100
    assert data["pricing_version"].startswith("2026-11-29+")
    res = runner.invoke(app, ["cache", "audit", "--ltf", str(FIX / "ltf" / "exact.ltf.jsonl")])
    assert res.exit_code == 0
    assert runner.invoke(app, ["cache", "audit", "--since", "soon"]).exit_code == 2
