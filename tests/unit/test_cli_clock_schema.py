from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lookahead import __version__
from lookahead.clock import Clock, MonotonicClock, VirtualClock
from lookahead.ltf.io import write_sessions
from lookahead.ltf.jsonschema import ltf_json_schema, ltf_json_schema_text
from lookahead.ui.cli import app
from tests.unit.test_schema import session, tc

REPO = Path(__file__).resolve().parents[2]
runner = CliRunner()


def test_committed_json_schema_is_current() -> None:
    committed = (REPO / "docs/ltf/schema.json").read_text(encoding="utf-8")
    assert committed == ltf_json_schema_text(), "run `make schema`"


def test_json_schema_shape() -> None:
    s = ltf_json_schema()
    assert s["$schema"].endswith("2020-12/schema")
    assert {"session_id", "source", "steps", "timing_quality"} <= set(s["properties"])
    assert "ToolCall" in s["$defs"]


def test_cli_version_and_schema(tmp_path: Path) -> None:
    r = runner.invoke(app, ["version"])
    assert r.exit_code == 0
    assert r.stdout.strip() == __version__
    r = runner.invoke(app, ["ltf", "schema"])
    assert r.exit_code == 0
    assert json.loads(r.stdout)["title"].startswith("Lookahead Trace Format")
    out = tmp_path / "s.json"
    r = runner.invoke(app, ["ltf", "schema", "--out", str(out)])
    assert r.exit_code == 0
    assert out.read_text() == ltf_json_schema_text()


def test_cli_validate(tmp_path: Path) -> None:
    from lookahead.ltf.schema import Step

    good = tmp_path / "good.jsonl"
    write_sessions(good, [session(steps=[Step(step_idx=0, tool_calls=[tc()])])])
    r = runner.invoke(app, ["ltf", "validate", str(good)])
    assert r.exit_code == 0, r.stdout
    assert r.stdout.startswith("OK")
    r = runner.invoke(app, ["ltf", "validate", "--json", str(good)])
    assert json.loads(r.stdout)["ok"] is True

    bad = tmp_path / "bad.jsonl"
    bad.write_text("{nope\n")
    r = runner.invoke(app, ["ltf", "validate", str(good), str(bad)])
    assert r.exit_code == 1
    assert "FAIL" in r.stdout


def test_clocks() -> None:
    real = MonotonicClock()
    assert isinstance(real, Clock)
    a = real.monotonic()
    assert real.monotonic() >= a
    assert real.wall() > 1.6e9

    v = VirtualClock(start=10.0, wall_origin=1000.0)
    assert isinstance(v, Clock)
    assert (v.monotonic(), v.wall()) == (10.0, 1000.0)
    v.advance(2.5)
    assert (v.monotonic(), v.wall()) == (12.5, 1002.5)
    v.set(20.0)
    assert v.monotonic() == 20.0
    with pytest.raises(ValueError, match="backwards"):
        v.advance(-1)
    with pytest.raises(ValueError, match="backwards"):
        v.set(1.0)


def test_logging_configures_json() -> None:
    from lookahead.log import configure, get_logger

    configure()
    configure()  # idempotent
    assert get_logger("x") is not None
