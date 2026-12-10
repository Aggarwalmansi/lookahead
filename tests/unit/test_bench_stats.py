from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.bench.stats import (
    _ranks,
    bootstrap_median_ci,
    per_task,
    summarise,
    wilcoxon,
)


def test_ranks_average_ties() -> None:
    assert _ranks([3.0, 1.0, 3.0, 2.0]) == [3.5, 1.0, 3.5, 2.0]


def test_wilcoxon_exact_small_case() -> None:
    # All 5 positive: W+ = 15, P(W+ = 15) = 1/32, two-sided p = 2/32.
    w = wilcoxon([1, 2, 3, 4, 5])
    assert w.exact
    assert w.n == 5
    assert w.w_plus == 15
    assert w.p_value == pytest.approx(2 / 32)
    assert wilcoxon([0, 0]).p_value == 1.0
    assert wilcoxon([1, -1]).p_value == 1.0


@given(st.lists(st.integers(-50, 50).filter(lambda x: x != 0), min_size=1, max_size=12))
def test_wilcoxon_symmetric_and_bounded(d: list[int]) -> None:
    a = wilcoxon([float(x) for x in d])
    b = wilcoxon([-float(x) for x in d])
    assert 0.0 < a.p_value <= 1.0
    assert a.p_value == pytest.approx(b.p_value)


def test_wilcoxon_matches_scipy_without_ties() -> None:
    sp = pytest.importorskip("scipy.stats")
    d = [0.4, -1.3, 2.2, 3.1, 0.9, 1.7, -0.2, 2.8, 1.1, 0.6, 4.0, -0.7]
    ref = sp.wilcoxon(d, method="exact")
    assert wilcoxon(d).p_value == pytest.approx(float(ref.pvalue), rel=1e-9)


def test_wilcoxon_normal_approximation_for_large_n() -> None:
    w = wilcoxon([float(i % 7 + 1) for i in range(80)])
    assert not w.exact
    assert w.p_value < 1e-10


def test_bootstrap_is_seeded_and_brackets_the_median() -> None:
    xs = [1.0, 1.1, 0.9, 1.05, 1.2, 0.95, 1.0, 1.02]
    lo, hi = bootstrap_median_ci(xs, seed=1)
    assert (lo, hi) == bootstrap_median_ci(xs, seed=1)
    assert lo <= 1.01 <= hi
    assert all(math.isnan(x) for x in bootstrap_median_ci([], seed=1))


def _row(task: str, cfg: str, rep: int, wall: float, tool: float, hits: int = 0) -> dict:
    return {
        "kind": "replay",
        "task": task,
        "config": cfg,
        "rep": rep,
        "wall_s": wall,
        "tool_s": tool,
        "llm_s": wall - tool,
        "metrics": {"hits": hits, "partial_hits": 0, "cpu_seconds_wasted": 0.5},
        "evaluation": {"resolved": True},
        "prompts_match_recording": True,
    }


def test_per_task_medians_and_summary() -> None:
    rows = []
    for t in ("a", "b", "c"):
        for rep, jitter in enumerate((0.0, 0.2, -0.1)):
            rows.append(_row(t, "off", rep, 10.0 + jitter, 4.0))
            rows.append(_row(t, "on", rep, 8.0 + jitter, 2.0, hits=2))
    rows.append({"kind": "replay", "task": "a", "config": "on", "rep": 9, "error": "x"})
    table = per_task(rows)
    assert table[("a", "off")].reps == 3
    assert table[("a", "off")].wall_s == pytest.approx(10.0)
    (s,) = summarise(table, ["on"])
    assert s.n_tasks == 3
    assert s.median_speedup == pytest.approx(10.0 / 8.0)
    assert s.ci_low == pytest.approx(1.25)
    assert s.ci_high == pytest.approx(1.25)
    assert s.median_ceiling == pytest.approx(10.0 / 6.0)  # all 4 tool seconds hidden
    assert s.hits == 6
    assert s.cpu_wasted_s == pytest.approx(1.5)
    assert s.resolve_same_as_off
    assert s.prompts_match
    assert s.wilcoxon.n == 3
    assert s.wilcoxon.p_value == pytest.approx(0.25)
    assert summarise(table, ["absent"]) == []
