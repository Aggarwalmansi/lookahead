"""E9 verdict logic (lookahead.sim.validate)."""

from __future__ import annotations

from lookahead.sim.validate import Comparison, _live, verdicts


def _c(config: str, live: float, sim: float, lh: int, sh: int) -> Comparison:
    rel = None if live == 0 else abs(sim - live) / abs(live)
    return Comparison(
        task="t", config=config, live_off_s=10.0, live_cfg_s=10.0 * (1 - live),
        live_reduction=live, sim_baseline_s=10.0, sim_s=10.0 * (1 - sim),
        sim_reduction=sim, gap_pp=100 * (sim - live), rel_err=rel, live_hits=lh,
        sim_hits=sh, hit_err=abs(sh - lh) / max(lh, 1), stale_hits=0,
    )  # fmt: skip


def test_verdict_passes_within_both_thresholds() -> None:
    (v,) = verdicts([_c("oracle", 0.20, 0.21, 10, 10), _c("oracle", 0.10, 0.105, 4, 4)])
    assert v.passed
    assert v.n_tasks == 2
    assert v.hits_within == 2


def test_verdict_fails_on_relative_error_or_hits() -> None:
    (rel,) = verdicts([_c("on", 0.10, 0.20, 3, 3)])
    assert not rel.passed
    (hits,) = verdicts([_c("on", 0.10, 0.10, 10, 5)])
    assert not hits.passed
    assert hits.hits_within == 0


def test_undefined_relative_error_never_passes() -> None:
    (v,) = verdicts([_c("on", 0.0, 0.0, 0, 0)])
    assert v.median_rel_err is None
    assert v.n_rel_defined == 0
    assert not v.passed


def test_live_medians_skip_errors_and_records() -> None:
    rows = [
        {"kind": "replay", "task": "t", "config": "on", "run_s": 4.0, "hits": 1},
        {"kind": "replay", "task": "t", "config": "on", "run_s": 6.0, "hits": 3},
        {"kind": "replay", "task": "t", "config": "on", "run_s": 99.0, "error": "x"},
        {"kind": "record", "task": "t", "config": "record", "run_s": 50.0},
    ]
    out = _live(rows)
    assert set(out) == {("t", "on")}
    assert out[("t", "on")][0] == 5.0
