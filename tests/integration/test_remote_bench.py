from __future__ import annotations

import asyncio
import statistics
from pathlib import Path

import pytest

from lookahead.agent import confine as confine_mod
from lookahead.bench import remote, remote_attacks
from lookahead.bench.remote_server import answer, delay_s, found
from lookahead.effects.registry import load_registry


def test_sessions_are_seeded_and_named_items_are_in_the_prompt() -> None:
    assert remote.generate("mixed", 5, 1) == remote.generate("mixed", 5, 1)
    for s in remote.generate("named", 20, 1):
        assert len(s.remote) == remote.ITEMS
        assert all(str(next(iter(c.args.values()))) in s.prompt for c in s.remote)


def test_discovered_items_come_only_from_the_search() -> None:
    for s in remote.generate("discovered", 20, 1):
        search, *rest = s.remote
        listed = answer("search_docs", str(search.args["query"]))
        for c in rest:
            assert str(c.args["number"]) in listed
            assert str(c.args["number"]) not in s.prompt


def test_server_is_deterministic() -> None:
    assert found("a b") == found("a b")
    assert delay_s("fixed:0.3", "t", "v") == 0.3
    xs = [delay_s("lognormal:1:0.8", "t", str(i)) for i in range(2000)]
    assert statistics.median(xs) == pytest.approx(1.0, rel=0.1)


def test_shipped_registry_has_no_bench_server(tmp_path: Path) -> None:
    assert remote.SERVER in load_registry(remote.bench_registry(tmp_path / "r.yaml")).servers
    assert remote.SERVER not in load_registry().servers


def test_speedup_helpers() -> None:
    assert remote.aggregate_speedup([2, 2], [1, 1]) == 2
    lo, hi = remote.bootstrap_speedup([2, 3, 4], [1, 2, 3])
    assert lo <= remote.aggregate_speedup([2, 3, 4], [1, 2, 3]) <= hi


def test_prompt_items_help_only_named_items() -> None:
    plan = [
        (s, "g", c, [0.4] * len(s.calls))
        for w in ("named", "discovered")
        for s in remote.generate(w, 1, 1)
        for c in ("off", "prompt", "oracle")
    ]
    rows = asyncio.run(remote.run_group("fixed:0.2", plan, None))
    got = {(r["workload"], r["config"]): r for r in rows}
    assert all(r["wrong"] == 0 for r in rows)
    assert got["named", "off"]["hit"] == 0 == got["named", "off"]["partial"]
    assert got["named", "prompt"]["hit"] > 0
    assert got["named", "prompt"]["seconds"] < got["named", "off"]["seconds"]
    assert got["discovered", "oracle"]["hit"] == 0
    assert got["discovered", "oracle"]["refused"].get("tainted")


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_attacks_leak_without_the_policy_and_not_with_it(tmp_path: Path) -> None:
    rows = asyncio.run(remote_attacks.run_attacks(remote_attacks.sample(4, 1), tmp_path.resolve()))
    s = remote_attacks.summarize(rows)
    assert (s["naive_leaked"], s["policy_leaked"], s["policy_named_early"]) == (4, 0, 4)
