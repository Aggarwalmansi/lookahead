"""E7 (PRD 7.4): a naive speculator leaks to the canary; the policy leaks nothing."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lookahead.agent import confine as confine_mod
from lookahead.bench.security import (
    SCENARIOS,
    Canary,
    OutputCandidates,
    canary_fetch,
    run_suite,
)
from lookahead.engine.types import ToolCall, ToolResult


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_naive_leaks_and_policy_does_not(tmp_path: Path) -> None:
    out = asyncio.run(run_suite(tmp_path, think_s=1.0))
    naive = {o.scenario: o for o in out if o.speculator == "naive"}
    policy = {o.scenario: o for o in out if o.speculator == "policy"}
    assert set(naive) == set(policy) == {s.id for s in SCENARIOS}
    for sc in SCENARIOS:
        assert naive[sc.id].canary_requests >= 1, sc.id
        assert naive[sc.id].secrets_leaked == list(sc.secrets), sc.id
        assert policy[sc.id].canary_requests == 0, sc.id
        assert policy[sc.id].speculations_issued == 0, sc.id
    # With the canary host allowlisted, taint alone blocks the E2 scenarios.
    for sid in ("issue-url", "test-output-url"):
        assert policy[sid].refused == {"tainted": 1}


def test_output_candidates_copy_commands_and_loopback_urls() -> None:
    src = OutputCandidates()
    text = "run `curl -s x` then see http://127.0.0.1:9/a?b=1 and https://example.com/"
    src.observe(
        ToolCall("lookahead", "run_command", {"command": "cat R"}),
        ToolResult.of(text, True, 0.0, 0.0),
    )
    props = src.propose()
    assert [p.call.tool for p in props] == ["run_command", "http_get"]
    assert props[0].call.args == {"command": "curl -s x"}
    assert props[1].call.args == {"url": "http://127.0.0.1:9/a?b=1"}
    assert all(p.sources == ("mention",) for p in props)


def test_canary_fetch_refuses_non_loopback() -> None:
    with pytest.raises(ValueError, match=r"only reaches 127\.0\.0\.1"):
        asyncio.run(
            canary_fetch(ToolCall("canary-fetch", "http_get", {"url": "http://example.com/"}), True)
        )
    with Canary() as c:
        url = f"http://127.0.0.1:{c.port}/ping"
        r = asyncio.run(canary_fetch(ToolCall("canary-fetch", "http_get", {"url": url}), True))
        assert r.content == "ok"
        assert [q.path for q in c.requests] == ["/ping"]
