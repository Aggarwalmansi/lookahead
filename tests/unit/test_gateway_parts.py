"""Gateway pieces: wrap/unwrap, upstream config, modes, breaker, hedging, retries,
rate limits, top (PRD 10.2, 10.4, 7.5, 14.4)."""

from __future__ import annotations

import asyncio
import json
import os
import random
import stat
from pathlib import Path
from typing import Any

import pytest

from lookahead.clock import VirtualClock
from lookahead.engine.metrics import Metrics
from lookahead.engine.scheduler import TokenBucket
from lookahead.gateway.breaker import Breaker, BreakerState
from lookahead.gateway.config import (
    UpstreamSpec,
    dump_toml,
    expand,
    is_stdio,
    load_all,
    load_project,
    package_identity,
    save_all,
    upstreams_file,
)
from lookahead.gateway.hedging import LatencyTracker, TransportError, hedged, with_retries
from lookahead.gateway.modes import ModeError, set_mode, shadow_record
from lookahead.gateway.ratelimit import acquire_real
from lookahead.gateway.upstream import call_result, result_of
from lookahead.gateway.wrap import WrapError, apply_wrap, plan_wrap, status, unwrap
from lookahead.ui.top import load, render

ORIG = (
    b'{\n    "mcpServers": {\n        "git": {"command": "uvx", "args": ["mcp-server-git"]},\n'
    b'        "remote": {"type": "http", "url": "https://example.invalid/mcp"},\n'
    b'        "fs": {"type": "stdio", "command": "npx", "args": ["-y", '
    b'"@modelcontextprotocol/server-filesystem", "."], "env": {"T": "${TOKEN}"}}\n'
    b'    },\n    "other": 1\n}\n'
)


@pytest.fixture(autouse=True)
def lh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "lh"
    monkeypatch.setenv("LOOKAHEAD_HOME", str(h))
    return h


# -- wrap / unwrap ------------------------------------------------------------------


def test_wrap_unwrap_round_trip_is_byte_identical(tmp_path: Path) -> None:
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / ".mcp.json").write_bytes(ORIG)
    plan = plan_wrap(proj, test_command="/x/python -m pytest -q")
    assert set(plan.moved) == {"git", "fs"}
    assert plan.kept == ["remote"]
    assert '+    "lookahead"' in plan.diff() or "lookahead" in plan.diff()
    apply_wrap(plan)
    wrapped = json.loads((proj / ".mcp.json").read_text())
    assert set(wrapped["mcpServers"]) == {"remote", "lookahead"}
    assert wrapped["other"] == 1
    gw_args = wrapped["mcpServers"]["lookahead"]["args"]
    assert gw_args[-5:] == [
        "run",
        "--project",
        str(proj.resolve()),
        "--test-command",
        "/x/python -m pytest -q",
    ]
    ups = load_project(proj)
    assert [u.name for u in ups] == ["fs", "git"]
    assert ups[0].env == {"T": "${TOKEN}"}  # kept unexpanded on disk
    assert stat.S_IMODE(os.stat(upstreams_file()).st_mode) == 0o600
    assert status(proj)["wrapped"] is True
    with pytest.raises(WrapError, match="already"):
        plan_wrap(proj)
    assert "would restore" in unwrap(proj, dry_run=True)
    unwrap(proj)
    assert (proj / ".mcp.json").read_bytes() == ORIG
    assert load_project(proj) == []
    assert status(proj) == {"project": str(proj.resolve()), "wrapped": False}


def test_unwrap_refuses_edited_config_and_handles_missing_file(tmp_path: Path) -> None:
    proj = tmp_path / "p"
    proj.mkdir()
    apply_wrap(plan_wrap(proj))  # no .mcp.json before
    assert (proj / ".mcp.json").exists()
    (proj / ".mcp.json").write_text("{}\n")
    with pytest.raises(WrapError, match="changed since wrap"):
        unwrap(proj)
    assert status(proj)["config_unchanged_since_wrap"] is False
    unwrap(proj, force=True)
    assert not (proj / ".mcp.json").exists()
    with pytest.raises(WrapError, match="not wrapped"):
        unwrap(proj)


def test_wrap_rejects_unverified_agents_and_bad_files(tmp_path: Path) -> None:
    proj = tmp_path / "p"
    proj.mkdir()
    for agent in ("cursor", "codex", "cline"):
        with pytest.raises(WrapError, match="could not be verified"):
            plan_wrap(proj, agent=agent)
    with pytest.raises(WrapError, match="unknown agent"):
        plan_wrap(proj, agent="vim")
    (proj / ".mcp.json").write_text("[]")
    with pytest.raises(WrapError, match="not a JSON object"):
        plan_wrap(proj)
    (proj / ".mcp.json").write_text('{"mcpServers": []}')
    with pytest.raises(WrapError, match="not an object"):
        plan_wrap(proj)
    (proj / ".mcp.json").write_text('{"mcpServers": {"lookahead": {"command": "x"}}}')
    with pytest.raises(WrapError, match="already has"):
        plan_wrap(proj)


# -- upstream config -----------------------------------------------------------------


def test_expand_package_identity_and_toml() -> None:
    assert expand("${A}/${B:-x}/${C}", {"A": "1"}) == "1/x/${C}"
    assert package_identity("npx", ["-y", "@modelcontextprotocol/server-filesystem@1.0", "."]) == (
        "@modelcontextprotocol/server-filesystem"
    )
    assert package_identity("uvx", ["mcp-server-git==0.6"]) == "mcp-server-git"
    assert package_identity("docker", ["run", "ghcr.io/github/github-mcp-server:v1"]) == (
        "ghcr.io/github/github-mcp-server"
    )
    assert package_identity("/opt/bin/github-mcp-server", ["stdio"]) == "github-mcp-server"
    assert package_identity("node", ["evil-mcp-server-git.js"]) is None
    assert is_stdio({"command": "x"})
    assert is_stdio({"type": "stdio", "command": "x"})
    assert not is_stdio({"type": "http", "url": "u"})
    s = UpstreamSpec("a", "${CMD:-cat}", ("${X}",), {"K": "${Y:-d}"}, cwd="/w")
    r = s.resolved({"X": "1"})
    assert (r.command, r.args, dict(r.env)) == ("cat", ("1",), {"K": "d"})
    assert UpstreamSpec.from_mapping("a", s.to_mapping()) == s
    text = dump_toml(
        {"/p": {"s": {"command": "x", "args": ['q"\\'], "env": {"A": "\n"}, "n": 3, "b": True}}}
    )
    import tomllib

    assert tomllib.loads(text)["projects"]["/p"]["servers"]["s"]["args"] == ['q"\\']
    with pytest.raises(TypeError):
        dump_toml({"/p": {"s": {"x": object()}}})
    save_all({"/p": {"s": {"command": "x"}}})
    assert load_all() == {"/p": {"s": {"command": "x"}}}


# -- modes ----------------------------------------------------------------------------


def test_mode_switch_requires_clean_shadow_record(tmp_path: Path) -> None:
    cfg, sess = tmp_path / "config.toml", tmp_path / "sessions"
    with pytest.raises(ModeError, match="one of"):
        set_mode("fast", cfg, sess)
    with pytest.raises(ModeError, match="no shadow comparisons"):
        set_mode("on", cfg, sess)
    sess.mkdir()
    m = Metrics(shadow_compared=5, shadow_mismatches=1)
    (sess / "a.metrics.json").write_text(json.dumps({"metrics": m.to_json()}))
    assert shadow_record(sess) == (5, 1)
    with pytest.raises(ModeError, match="mismatch"):
        set_mode("on", cfg, sess)
    set_mode("on", cfg, sess, force=True)
    assert cfg.read_text() == 'mode = "on"\n'
    cfg.write_text('mode = "on"\n[effects]\nallow_hosts = []\n')
    set_mode("shadow", cfg, sess)
    assert cfg.read_text() == 'mode = "shadow"\n[effects]\nallow_hosts = []\n'


# -- breaker, hedging, retries, rate limit ------------------------------------------------


def test_breaker_states() -> None:
    clock = VirtualClock()
    b = Breaker(clock, threshold=2, cooldown_s=30)
    assert b.allow()
    b.failure()
    assert b.state is BreakerState.CLOSED
    b.failure()
    assert b.state is BreakerState.OPEN
    assert not b.allow()
    clock.advance(30)
    assert b.allow()
    assert b.state is BreakerState.HALF_OPEN
    assert not b.allow()  # one probe at a time
    b.failure()
    assert b.state is BreakerState.OPEN
    clock.advance(30)
    assert b.allow()
    b.success()
    assert b.state is BreakerState.CLOSED
    assert b.failures == 0


class FakeTime:
    """Virtual sleep for asyncio code: time moves only when every task waits."""

    def __init__(self) -> None:
        self.now = 0.0

    async def sleep(self, s: float) -> None:
        self.now += s
        await asyncio.sleep(0)


def test_hedging_and_latency_tracker() -> None:
    lt = LatencyTracker(min_n=3)
    assert lt.p95("k") is None
    for x in (0.1, 0.2, 0.3, 5.0):
        lt.observe("k", x)
    assert lt.p95("k") == 5.0

    async def main() -> None:
        calls = {"n": 0}
        slow_first = asyncio.Event()

        async def make() -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                await slow_first.wait()  # the first copy never answers
                return "first"
            return "second"

        async def sleep(_: float) -> None:
            await asyncio.sleep(0)

        r, did = await hedged(make, after_s=0.01, sleep=sleep)
        assert (r, did, calls["n"]) == ("second", True, 2)

        async def fast() -> str:
            return "x"

        assert await hedged(fast, None) == ("x", False)

        async def never(_: float) -> None:
            await asyncio.Event().wait()

        assert await hedged(fast, 1.0, sleep=never) == ("x", False)

    asyncio.run(main())


def test_retries_idempotent_only_with_jitter() -> None:
    async def main() -> None:
        ft = FakeTime()
        n = {"k": 0}

        async def flaky() -> str:
            n["k"] += 1
            if n["k"] < 3:
                raise TransportError("down")
            return "ok"

        assert await with_retries(flaky, True, sleep=ft.sleep, rng=random.Random(0)) == "ok"
        assert n["k"] == 3
        assert 0 < ft.now <= 0.1 + 0.2
        n["k"] = 0
        with pytest.raises(TransportError):
            await with_retries(flaky, False, sleep=ft.sleep)
        assert n["k"] == 1  # never repeated when not idempotent

        async def dead() -> str:
            raise TransportError("x")

        with pytest.raises(TransportError):
            await with_retries(dead, True, tries=2, sleep=ft.sleep, retry_after=lambda e: 7.0)

    asyncio.run(main())


def test_acquire_real_waits_for_tokens() -> None:
    clock = VirtualClock()
    b = TokenBucket(rate_per_s=2.0, burst=1.0, clock=clock)

    async def main() -> float:
        async def sleep(s: float) -> None:
            clock.advance(s)

        await acquire_real(b, sleep)
        return await acquire_real(b, sleep)

    waited = asyncio.run(main())
    assert waited == pytest.approx(0.5)


def test_result_round_trip() -> None:
    from mcp import types

    r = types.CallToolResult(content=[types.TextContent(type="text", text="hi")], is_error=False)
    tr = result_of(r, 0.1)
    assert tr.ok
    assert tr.nbytes > 0
    assert tr.duration_s == 0.1
    assert call_result(tr) == r
    from lookahead.engine.types import ToolResult

    back = call_result(ToolResult.of("text", ok=False))
    assert isinstance(back, types.CallToolResult)
    assert back.is_error
    assert isinstance(back.content[0], types.TextContent)
    assert back.content[0].text == "text"


def test_result_drops_upstream_identity_and_keeps_input_required() -> None:
    from mcp import types

    stamp = {"io.modelcontextprotocol/serverInfo": {"name": "up", "version": "1"}}
    r = types.CallToolResult(content=[], _meta={**stamp, "k": 1})
    assert result_of(r, 0.0).content["_meta"] == {"k": 1}  # type: ignore[index]
    assert "_meta" not in result_of(types.CallToolResult(content=[], _meta=stamp), 0.0).content
    ir = types.InputRequiredResult(request_state="s1")
    tr = result_of(ir, 0.0)
    assert not tr.ok  # not a finished call
    assert call_result(tr) == ir


# -- top ------------------------------------------------------------------------------------


def test_top_load_and_render(tmp_path: Path) -> None:
    from rich.console import Console

    assert load(tmp_path) is None
    (tmp_path / "latest").write_text("s1\n")
    assert load(tmp_path) is None
    data: dict[str, Any] = {
        "session_id": "s1",
        "mode": "shadow",
        "metrics": Metrics().to_json(),
        "upstreams": {
            "fake": {
                "tools": 3,
                "breaker": "closed",
                "restarts": 0,
                "hedges": 0,
                "retries": 0,
                "error": None,
            }
        },
    }
    (tmp_path / "s1.metrics.json").write_text(json.dumps(data))
    step = {
        "record": "step",
        "tool_calls": [
            {
                "step_idx": 0,
                "tool_raw": "read_file",
                "effect": "E0_LOCAL_READ",
                "t_start": 0.0,
                "t_end": 0.002,
                "output_bytes": 5,
                "spec": {"outcome": "hit"},
            }
        ],
    }
    (tmp_path / "s1.ltf.jsonl").write_text(json.dumps(step) + "\n")
    d = load(tmp_path)
    assert d is not None
    assert len(d["recent"]) == 1
    con = Console(record=True, width=140)
    con.print(render(d))
    out = con.export_text()
    assert "read_file" in out
    assert "hit" in out
    assert "fake" in out
