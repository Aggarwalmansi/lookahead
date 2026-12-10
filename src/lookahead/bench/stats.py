"""Benchmark statistics (PRD 13.5): paired comparisons over tasks.

- **Per task and configuration:** the median over replay repetitions of
  wall time (the agent loop's ``run_s``), tool time and LLM time.
- **Speedup of a configuration on a task:** median ``off`` wall time
  divided by its own median wall time.
- **Effect size:** the median of the per-task speedups, with a percentile
  bootstrap 95% CI over tasks (seeded).
- **Test:** Wilcoxon signed-rank on the paired per-task wall times
  (``off`` - config). The p-value is exact: it enumerates every sign
  assignment of the ranks, with average ranks for ties and zero
  differences dropped (Wilcoxon's method). Above 60 non-zero pairs it
  falls back to the normal approximation with a tie correction.
- **Amdahl ceiling of a task:** ``off`` wall time divided by
  ``off`` wall - ``off`` tool time. That is the speedup if every tool
  second were hidden. PRD 17.4 shows it next to every speedup.

All functions are pure; ``numpy`` is the only dependency.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Any

import numpy as np

EXACT_MAX_N = 60


@dataclass(frozen=True)
class Wilcoxon:
    n: int  # non-zero pairs
    w_plus: float
    p_value: float
    exact: bool


def _ranks(xs: Sequence[float]) -> list[float]:
    """Average ranks (1-based) of ``xs``."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def wilcoxon(diffs: Sequence[float]) -> Wilcoxon:
    """Two-sided Wilcoxon signed-rank test of ``diffs`` against 0."""
    d = [x for x in diffs if x != 0]
    n = len(d)
    if n == 0:
        return Wilcoxon(0, 0.0, 1.0, True)
    r = _ranks([abs(x) for x in d])
    w_plus = sum(rk for rk, x in zip(r, d, strict=True) if x > 0)
    if n <= EXACT_MAX_N:
        # Exact null distribution of W+ over the 2^n sign assignments, by DP on
        # doubled ranks (average ranks are multiples of 1/2).
        r2 = [round(2 * x) for x in r]
        total = sum(r2)
        counts = np.zeros(total + 1, dtype=np.float64)
        counts[0] = 1.0
        for v in r2:
            counts[v:] = counts[v:] + counts[: total + 1 - v].copy()
        probs = counts / counts.sum()
        w2 = round(2 * w_plus)
        lo = probs[: w2 + 1].sum()
        hi = probs[w2:].sum()
        return Wilcoxon(n, w_plus, float(min(1.0, 2 * min(lo, hi))), True)
    mean = n * (n + 1) / 4
    ties: dict[float, int] = defaultdict(int)
    for x in r:
        ties[x] += 1
    var = n * (n + 1) * (2 * n + 1) / 24 - sum(t**3 - t for t in ties.values()) / 48
    z = (w_plus - mean) / math.sqrt(var) if var > 0 else 0.0
    p = math.erfc(abs(z) / math.sqrt(2))
    return Wilcoxon(n, w_plus, float(min(1.0, p)), False)


def bootstrap_median_ci(
    xs: Sequence[float], seed: int, n_boot: int = 10_000, level: float = 0.95
) -> tuple[float, float]:
    """Percentile bootstrap CI of the median of ``xs``."""
    a = np.asarray(xs, dtype=float)
    if len(a) == 0:
        return (math.nan, math.nan)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(a), size=(n_boot, len(a)))
    meds = np.median(a[idx], axis=1)
    q = (1 - level) / 2
    return (float(np.quantile(meds, q)), float(np.quantile(meds, 1 - q)))


def run_time(row: Mapping[str, Any]) -> float:
    """The agent loop's time (``run_s``); rows from before day 13 have only
    ``wall_s``, which also counts the environment's set-up."""
    return float(row["run_s"] if "run_s" in row else row["wall_s"])


@dataclass(frozen=True)
class TaskConfig:
    task: str
    config: str
    reps: int
    wall_s: float
    tool_s: float
    llm_s: float
    hits: int
    partial_hits: int
    cpu_wasted_s: float
    resolved: bool | None
    prompts_match: bool


def per_task(rows: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], TaskConfig]:
    """Median over repetitions of each (task, config); errored rows are skipped."""
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        if r.get("kind") == "replay" and "error" not in r:
            groups[(r["task"], r["config"])].append(r)
    out = {}
    for (task, cfg), rs in groups.items():
        mets = [r.get("metrics") or {} for r in rs]
        res = {(r.get("evaluation") or {}).get("resolved") for r in rs}
        out[(task, cfg)] = TaskConfig(
            task=task,
            config=cfg,
            reps=len(rs),
            wall_s=median(run_time(r) for r in rs),
            tool_s=median(float(r["tool_s"]) for r in rs),
            llm_s=median(float(r["llm_s"]) for r in rs),
            hits=round(median(int(m.get("hits", 0)) for m in mets)),
            partial_hits=round(median(int(m.get("partial_hits", 0)) for m in mets)),
            cpu_wasted_s=median(float(m.get("cpu_seconds_wasted", 0.0)) for m in mets),
            resolved=res.pop() if len(res) == 1 else None,  # None: differed across reps
            prompts_match=all(bool(r.get("prompts_match_recording")) for r in rs),
        )
    return out


@dataclass(frozen=True)
class ConfigSummary:
    config: str
    n_tasks: int
    median_speedup: float
    ci_low: float
    ci_high: float
    wilcoxon: Wilcoxon
    median_ceiling: float
    median_wall_s: float
    median_tool_s: float
    hits: int
    partial_hits: int
    cpu_wasted_s: float
    resolved: int
    resolve_same_as_off: bool
    prompts_match: bool


def summarise(
    table: Mapping[tuple[str, str], TaskConfig],
    configs: Sequence[str],
    baseline: str = "off",
    seed: int = 13,
) -> list[ConfigSummary]:
    """One summary per configuration over the tasks that have both it and ``baseline``."""
    out = []
    for cfg in configs:
        tasks = sorted(t for (t, c) in table if c == cfg and (t, baseline) in table)
        if not tasks:
            continue
        base = [table[(t, baseline)] for t in tasks]
        cur = [table[(t, cfg)] for t in tasks]
        speed = [b.wall_s / c.wall_s for b, c in zip(base, cur, strict=True)]
        ceil = [b.wall_s / (b.wall_s - b.tool_s) if b.wall_s > b.tool_s else math.inf for b in base]
        lo, hi = bootstrap_median_ci(speed, seed)
        out.append(
            ConfigSummary(
                config=cfg,
                n_tasks=len(tasks),
                median_speedup=median(speed),
                ci_low=lo,
                ci_high=hi,
                wilcoxon=wilcoxon([b.wall_s - c.wall_s for b, c in zip(base, cur, strict=True)]),
                median_ceiling=median(ceil),
                median_wall_s=median(c.wall_s for c in cur),
                median_tool_s=median(c.tool_s for c in cur),
                hits=sum(c.hits for c in cur),
                partial_hits=sum(c.partial_hits for c in cur),
                cpu_wasted_s=sum(c.cpu_wasted_s for c in cur),
                resolved=sum(1 for c in cur if c.resolved),
                resolve_same_as_off=all(
                    b.resolved == c.resolved for b, c in zip(base, cur, strict=True)
                ),
                prompts_match=all(c.prompts_match for c in cur),
            )
        )
    return out
