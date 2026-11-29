"""`lookahead doctor` and `lookahead effects shell` (PRD 7.2 item 4, 14.1)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from lookahead.ui.cli import app

runner = CliRunner()


def test_doctor_defaults(tmp_path: Path) -> None:
    r = runner.invoke(app, ["doctor", "--config", str(tmp_path / "none.toml"), "--tools"])
    assert r.exit_code == 0, r.output
    assert "Mode: shadow" in r.output
    assert "Allowlisted hosts (E2): none" in r.output
    assert "User overrides: none" in r.output
    assert "claude-code:Bash  shell" in r.output


def test_doctor_shows_overrides(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[effects]\nallow_hosts = ["api.github.com"]\ntrust_annotations = ["mine"]\n'
        '[effects.servers]\ngh = "github-mcp-server"\n'
        '[effects.overrides]\n"claude-code:Read" = "E4"\n'
    )
    r = runner.invoke(app, ["doctor", "--config", str(cfg), "--tools"])
    assert r.exit_code == 0, r.output
    assert "claude-code:Read -> E4_LOCAL_WRITE" in r.output
    assert "claude-code:Read  E0_LOCAL_READ (override E4_LOCAL_WRITE)" in r.output
    assert "server gh = github-mcp-server" in r.output
    j = json.loads(runner.invoke(app, ["doctor", "--config", str(cfg), "--json"]).output)
    assert j["allow_hosts"] == ["api.github.com"]
    assert j["trust_annotations"] == ["mine"]
    assert sum(j["registry_counts"].values()) == len(j["tools"])


def test_effects_shell_command() -> None:
    r = runner.invoke(app, ["effects", "shell", "git status"])
    assert r.exit_code == 0
    assert r.output.startswith("E0_LOCAL_READ")
    r = runner.invoke(app, ["effects", "shell", "ls > x"])
    assert r.output.startswith("UNKNOWN: redirection")
