"""Parallel sweeps and summaries (PRD 12.3, 12.4; experiments E3, E4).

``run(sessions, configs, ...)`` simulates every session under every
configuration with ``multiprocessing``. Each worker loads the latency
models and the predictor bundle once. Results are deterministic for a
seed, whatever the number of workers: each session's random draws depend
only on ``(seed, session id)``, and predictors run with online learning
off.

``summarise`` reports, per configuration:
- median and mean speedup, with a bootstrap 95% CI over sessions;
- the aggregate speedup (total baseline time / total simulated time);
- the aggregate Amdahl ceiling, and the fraction of it achieved,
  ``(speedup - 1) / (ceiling - 1)``;
- accuracy (useful / finished speculations) and coverage (served /
  eligible calls);
- CPU-seconds wasted per second saved;
- stale hits, which must be 0 except under ``coherence="none"``.
"""

from __future__ import annotations

import multiprocessing as mp
import random
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from lookahead.sim.latency_models import LatencyModels
from lookahead.sim.replay import SimConfig, simulate
from lookahead.sim.trace import SimSession

_STATE: dict[str, Any] = {}

#: S1: tool-latency scale (PRD 12.3 row 3).
S1_SCALES: tuple[float, ...] = (0.25, 1.0, 4.0, 16.0)
#: S1 lines: no speculation is speedup 1 by construction; these are simulated.
S1_POLICIES: tuple[SimConfig, ...] = (
    SimConfig("ev", predictor="MIX", gate="ev"),
    SimConfig("oracle", predictor="oracle", gate="top1"),
)
#: S2: the speed-waste frontier (gate and budget rows of PRD 12.3).
S2_CONFIGS: tuple[SimConfig, ...] = (
    SimConfig("top1", gate="top1"),
    SimConfig("thr0.3", gate="thr:0.3"),
    SimConfig("thr0.5", gate="thr:0.5"),
    SimConfig("thr0.7", gate="thr:0.7"),
    SimConfig("ev", gate="ev"),
    SimConfig("ev-risk0.25", gate="ev", risk_aversion=0.25),
    SimConfig("ev-risk4", gate="ev", risk_aversion=4.0),
    SimConfig("ev-1slot-10cpu", gate="ev", max_concurrent=1, cpu_per_min=10.0),
    SimConfig("ev-4slot-120cpu", gate="ev", max_concurrent=4, cpu_per_min=120.0),
    SimConfig("oracle", predictor="oracle", gate="top1"),
)


def s1_configs(scales: Sequence[float] = S1_SCALES) -> list[SimConfig]:
    return [
        replace(p, name=f"{p.name}@x{s:g}", latency_scale=s) for s in scales for p in S1_POLICIES
    ]


def _init(latency_json: dict[str, Any], bundle_path: str | None) -> None:
    _STATE["latency"] = LatencyModels.from_json(latency_json)
    _STATE["bundle"] = None
    if bundle_path is not None:
        from lookahead.predict.runtime import load_bundle

        _STATE["bundle"] = load_bundle(Path(bundle_path))


def _factory(model: str) -> Any:
    b = _STATE["bundle"]
    if b is None:
        raise RuntimeError("no predictor bundle")
    return b.predictor(model=model, online=False)


def _work(job: tuple[SimSession, SimConfig]) -> dict[str, Any]:
    sess, cfg = job
    r = simulate(sess, cfg, _STATE["latency"], _factory if _STATE["bundle"] is not None else None)
    d = asdict(r)
    d.pop("extra", None)
    d["speedup"] = r.speedup
    d["ceiling"] = r.ceiling
    return d


def run(
    sessions: Sequence[SimSession],
    configs: Iterable[SimConfig],
    latency: LatencyModels,
    bundle_path: Path | None,
    workers: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, Any]]:
    jobs = [(s, c) for c in configs for s in sessions]
    n = len(jobs)
    out: list[dict[str, Any]] = []
    init_args = (latency.to_json(), str(bundle_path) if bundle_path else None)
    if workers == 1:
        _init(*init_args)
        for i, j in enumerate(jobs):
            out.append(_work(j))
            if progress:
                progress(i + 1, n)
        return out
    ctx = mp.get_context("spawn")
    with ctx.Pool(workers, initializer=_init, initargs=init_args) as pool:
        for i, d in enumerate(pool.imap(_work, jobs, chunksize=8)):
            out.append(d)
            if progress and (i + 1) % 500 == 0:
                progress(i + 1, n)
    return out


def _median(xs: Sequence[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def bootstrap(
    xs: Sequence[float], stat: Callable[[Sequence[float]], float], resamples: int, seed: int
) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(xs)
    vals = sorted(stat([xs[rng.randrange(n)] for _ in range(n)]) for _ in range(resamples))
    return vals[int(0.025 * resamples)], vals[min(resamples - 1, int(0.975 * resamples))]


def summarise(
    rows: Sequence[dict[str, Any]], resamples: int = 1000, seed: int = 0
) -> dict[str, Any]:
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(r["config"], []).append(r)
    out: dict[str, Any] = {}
    for name, rs in by.items():
        sp = [r["speedup"] for r in rs]
        base = sum(r["baseline_s"] for r in rs)
        sim = sum(r["sim_s"] for r in rs)
        hide = sum(r["hideable_s"] for r in rs)
        agg = base / sim if sim > 0 else 1.0
        ceil = base / (base - hide) if base > hide else float("inf")
        saved = base - sim
        done = sum(r["done"] for r in rs)
        served = sum(r["hits"] + r["partial_hits"] + r["cache_hits"] for r in rs)
        eligible = sum(r["eligible"] for r in rs)
        wasted = sum(r["cpu_wasted_s"] for r in rs)
        lo, hi = bootstrap(sp, _median, resamples, seed)
        mlo, mhi = bootstrap(sp, lambda x: sum(x) / len(x), resamples, seed + 1)
        out[name] = {
            "sessions": len(rs),
            "speedup_median": _median(sp),
            "speedup_median_ci95": [lo, hi],
            "speedup_mean": sum(sp) / len(sp),
            "speedup_mean_ci95": [mlo, mhi],
            "speedup_aggregate": agg,
            "ceiling_aggregate": ceil,
            "fraction_of_ceiling": (agg - 1) / (ceil - 1) if ceil > 1 else 0.0,
            "accuracy": sum(r["useful"] for r in rs) / done if done else 0.0,
            "coverage": served / eligible if eligible else 0.0,
            "issued": sum(r["issued"] for r in rs),
            "served": served,
            "eligible": eligible,
            "cpu_wasted_s": wasted,
            "seconds_saved": saved,
            "wasted_per_saved_s": wasted / saved if saved > 0 else None,
            "stale_hits": sum(r["stale_hits"] for r in rs),
            "baseline_s": base,
        }
    return out
