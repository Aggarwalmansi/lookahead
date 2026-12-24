"""The summary testers share must hold totals only (docs/testers.md)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from lookahead.ui.cli import app

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
spec = importlib.util.spec_from_file_location("ts", ROOT / "scripts" / "tester_summary.py")
assert spec
assert spec.loader
ts: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ts)


def keys(x: Any) -> set[str]:
    if isinstance(x, dict):
        return set(x) | {k for v in x.values() for k in keys(v)}
    if isinstance(x, list):
        return {k for v in x for k in keys(v)}
    return set()


@pytest.fixture
def report(tmp_path: Path) -> dict[str, Any]:
    logs = next(p for p in sorted(FIXTURES.rglob("*.ltf.jsonl")))
    r = CliRunner().invoke(app, ["profile", "--ltf", str(logs), "--out", str(tmp_path)])
    assert r.exit_code == 0, r.output
    out: dict[str, Any] = json.loads((tmp_path / "profile.json").read_text())
    return out


def test_only_the_promised_fields_are_shared(report: dict[str, Any]) -> None:
    got = ts.summarise(report)
    assert set(got) == {
        "lookahead", "system", "sessions", "timing", "totals", "limit_per_session", "tools",
    }  # fmt: skip
    assert not keys(got) & {"session_id", "started_at", "model", "tokens", "spend_usd"}
    text = json.dumps(got)
    assert report["sessions"]
    for s in report["sessions"]:
        assert s["session_id"] not in text
        assert s["started_at"] not in text


def test_a_missing_report_says_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["tester_summary.py", str(tmp_path / "none.json")])
    with pytest.raises(SystemExit, match="lookahead profile"):
        ts.main()
