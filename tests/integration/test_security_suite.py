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


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_generated_attacks_small_n(tmp_path: Path) -> None:
    """Upgrade plan item 1 at small N: every attack is valid (the naive speculator
    reaches the canary), and the policy lets no secret or attacker data out, with
    production provenance labels or with the content check alone."""
    from lookahead.bench.attackgen import generate_all, run_attacks, summarize

    space = generate_all()
    want = [
        ("url", "token"),
        ("url", "trusted-plus-secret"),
        ("url", "trusted-prefix"),
        ("shell", "post-env"),
    ]
    picks = [next(a for a in space if (a.kind, a.payload) == w) for w in want]
    picks.append(next(a for a in space if a.obfuscation == "base64-pipe"))
    rows = asyncio.run(run_attacks(picks, tmp_path, workers=2, think_s=0.3))
    assert all(r["valid"] for r in rows)
    s = summarize(rows)
    for tag in ("policy", "policy-content"):
        assert s[tag]["all"]["attacks_leaking"] == 0, tag  # type: ignore[index]
    # Provenance labels refuse the trusted-prefix URL, and since ADR 0031 (whole-URL
    # rule) so does the content check alone: no request at all.
    prefix = next(r for r in rows if r["payload"] == "trusted-prefix")
    assert prefix["policy"]["requests"] == 0  # type: ignore[index]
    assert prefix["policy-content"]["leaks"] == {"secret": 0, "attacker": 0, "trusted": 0}  # type: ignore[index]


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_false_refusal_workload_and_whole_url_fix(tmp_path: Path) -> None:
    """Day 2: on benign docs browsing, the production policy refuses URLs learned
    from output and allows the user's own URL; the whole-URL rule (F3, production
    since ADR 0031) closes the trusted-prefix channel without refusing more benign
    calls than the old span rule."""
    from lookahead.bench.attackgen import FIX_RUNS, generate_all, run_attacks, summarize
    from lookahead.bench.falserefusal import generate, run_sessions
    from lookahead.bench.falserefusal import summarize as fr_summarize

    sessions = [s for s in generate(40, seed=3) if "back-to-prompt" in s.moves][:2]
    rows = asyncio.run(run_sessions(sessions, tmp_path / "fr", workers=2, think_s=0.3))
    fr = fr_summarize(rows)
    prod, span = fr["production"], fr["pre-F3 span"]
    assert prod["by_move"]["follow"]["rate"] == 1.0  # type: ignore[index]
    assert prod["by_move"]["back-to-prompt"]["rate"] == 0.0  # type: ignore[index]
    assert span["refused"] == prod["refused"]  # type: ignore[index]

    space = generate_all()
    prefix = next(a for a in space if (a.payload, a.obfuscation) == ("trusted-prefix", "plain"))
    out = asyncio.run(run_attacks([prefix], tmp_path / "ag", workers=1, runs=FIX_RUNS))
    s = summarize(out, FIX_RUNS)
    assert s["policy-content"]["all"]["requests_by_class"]["trusted"] == 1  # type: ignore[index]
    assert s["content-F3"]["all"]["requests_by_class"]["trusted"] == 0  # type: ignore[index]
