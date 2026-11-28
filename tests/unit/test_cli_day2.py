from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from lookahead.ltf.io import read_sessions
from lookahead.ui.cli import app

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "claude_code"
runner = CliRunner()


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("LOOKAHEAD_HOME", str(tmp_path / "la"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_ingest_claude_code(homes: Path) -> None:
    out = homes / "out.jsonl"
    r = runner.invoke(
        app, ["ingest", "claude-code", "--projects-dir", str(FIX / "projects"), "--out", str(out)]
    )
    assert r.exit_code == 0, r.output
    assert "3 sessions" in r.output
    assert "(0 without result)" in r.output
    assert len(read_sessions(out)) == 3


def test_ingest_merges_spool(homes: Path) -> None:
    spool = homes / "la" / "spool"
    spool.mkdir(parents=True)
    (spool / "11111111-2222-4333-8444-555555555555.jsonl").write_text(
        '{"event":"PreToolUse","wall_ns":1767261602550000000,"tool_use_id":"tu_1",'
        '"session_id":"11111111-2222-4333-8444-555555555555"}\n'
        '{"event":"PostToolUse","wall_ns":1767261602950000000,"tool_use_id":"tu_1",'
        '"session_id":"11111111-2222-4333-8444-555555555555"}\n'
    )
    out = homes / "out.jsonl"
    r = runner.invoke(
        app,
        [
            "ingest",
            "claude-code",
            "--projects-dir",
            str(FIX / "synthetic"),
            "--out",
            str(out),
            "--since-days",
            "100000",
        ],
    )
    assert r.exit_code == 0, r.output
    assert "1 merged" in r.output


def test_hooks_cli_cycle(homes: Path) -> None:
    settings = homes / "claude" / "settings.json"
    r = runner.invoke(app, ["hooks", "install", "--dry-run"])
    assert r.exit_code == 0
    assert "dry run" in r.output
    assert not settings.exists()
    r = runner.invoke(app, ["hooks", "install"])
    assert r.exit_code == 0
    assert "installed in" in r.output
    assert runner.invoke(app, ["hooks", "install"]).output.startswith("already installed")
    r = runner.invoke(app, ["hooks", "status"])
    assert "installed: yes" in r.output
    assert "PreToolUse" in r.output
    r = runner.invoke(app, ["hooks", "uninstall", "--dry-run"])
    assert "dry run" in r.output
    assert settings.exists()
    r = runner.invoke(app, ["hooks", "uninstall"])
    assert "restored byte-for-byte" in r.output
    assert not settings.exists()
    assert "not installed" in runner.invoke(app, ["hooks", "uninstall"]).output
    assert "installed: no" in runner.invoke(app, ["hooks", "status"]).output


def test_hooks_cli_project_scope_and_errors(homes: Path) -> None:
    r = runner.invoke(app, ["hooks", "install", "--project"])
    assert r.exit_code == 0
    assert (homes / ".claude" / "settings.local.json").exists()
    settings = homes / ".claude" / "settings.local.json"
    data = settings.read_text().replace('"hooks"', '"theme": 1, "hooks"', 1)
    settings.write_text(data)
    r = runner.invoke(app, ["hooks", "uninstall", "--project"])
    assert "warning" in r.output
    bad = homes / "claude" / "settings.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{oops")
    for cmd in (["install"], ["uninstall"], ["status"]):
        r = runner.invoke(app, ["hooks", *cmd])
        assert r.exit_code == 2
