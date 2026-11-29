"""Causal evaluation harness (PRD 8.5).

Sessions are replayed in a fixed order (sorted by session id). At each
prediction point (the first event of a step) every model sees only earlier
events, predicts, and is scored; then the step's events are fed to
``update``, so online models (M1) learn as in deployment. All models share
one :class:`SessionState` and one argument ranker, so they differ only in
the tool-name distribution.

Per model and point: rank of the true tool (any tool of the step) and of the
true call (any call of the step, by signature) in the top-``k`` list; the
top candidate's probability and whether it hit; prediction latency.

Metrics: name top-1/top-3/MRR, exact-call top-1/top-3/MRR (MRR over the
top-``k`` list, 0 beyond it), coverage and precision of the top candidate at
confidence thresholds, ECE (15 equal-mass bins) and Brier score of the top
candidate's probability, p50/p99 latency. 95% CIs come from a bootstrap
over **repos**: 1,000 resamples of repos with replacement, each
recomputing the metric from the resampled repos' points.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from lookahead.clock import Clock, MonotonicClock
from lookahead.predict.events import CLASSES, END, Seq
from lookahead.predict.features import SessionState
from lookahead.predict.runtime import ArgsModel, NameModel, combine

THRESHOLDS = (0.3, 0.5, 0.7, 0.9)
ECE_BINS = 15


@dataclass
class ModelRecords:
    name: str
    name_rank: list[int] = field(default_factory=list)  # 1-based; 0 = not ranked
    exact_rank: list[int] = field(default_factory=list)  # 1..k; 0 = not in top-k
    p_top: list[float] = field(default_factory=list)
    hit_top: list[int] = field(default_factory=list)
    latency_s: list[float] = field(default_factory=list)


@dataclass
class Records:
    repo: list[str] = field(default_factory=list)
    source: list[str] = field(default_factory=list)
    is_end: list[int] = field(default_factory=list)
    #: true call among the candidates of its true tool (the exact-call ceiling)
    in_candidates: list[int] = field(default_factory=list)
    models: dict[str, ModelRecords] = field(default_factory=dict)


def run(
    seqs: Sequence[Seq],
    models: Sequence[NameModel],
    args: ArgsModel,
    k: int = 5,
    top_names: int = 3,
    clock: Clock | None = None,
    progress: Callable[[int], None] | None = None,
) -> Records:
    """Replay ``seqs`` causally through every model."""
    clk = clock or MonotonicClock()
    rec = Records(models={m.name: ModelRecords(m.name) for m in models})
    for n_seq, seq in enumerate(sorted(seqs, key=lambda s: s.session_id)):
        state_agent = seq.agent
        state = SessionState(agent_code=args.agent_code(state_agent))
        for i, step_events in seq.targets():
            assert len(state.calls) == i
            truth_tools = {c.tool for c in step_events}
            truth_sigs = {c.sig for c in step_events if not c.is_end}
            rec.repo.append(seq.repo_id)
            rec.source.append(seq.source)
            rec.is_end.append(int(END in truth_tools))
            args_for = _cached_args(args, state, state_agent)
            first = step_events[0]
            rec.in_candidates.append(
                int(not first.is_end and any(c.sig in truth_sigs for c, _ in args_for(first.tool)))
            )

            for m in models:
                t0 = clk.monotonic()
                dist = m.dist(state)
                cands = combine(dist, args_for, k, top_names)
                dt = clk.monotonic() - t0
                r = rec.models[m.name]
                order = sorted(range(len(dist)), key=lambda j: -dist[j])
                r.name_rank.append(
                    next((pos + 1 for pos, j in enumerate(order) if CLASSES[j] in truth_tools), 0)
                )
                r.exact_rank.append(
                    next((pos + 1 for pos, c in enumerate(cands) if c.sig in truth_sigs), 0)
                )
                r.p_top.append(cands[0].p if cands else 0.0)
                r.hit_top.append(int(bool(cands) and cands[0].sig in truth_sigs))
                r.latency_s.append(dt)
            for c in step_events:
                for m in models:
                    m.observe(state, c)
                state.update(c)
        if progress is not None:
            progress(n_seq + 1)
    return rec


def _cached_args(
    args: ArgsModel, state: SessionState, agent: str
) -> Callable[[str], list[tuple[Any, float]]]:
    """Score each tool's candidates once per point; all models share them."""
    cache: dict[str, list[tuple[Any, float]]] = {}

    def args_for(tool: str) -> list[tuple[Any, float]]:
        if tool not in cache:
            cache[tool] = args.scored(state, tool, agent)
        return cache[tool]

    return args_for


# -- metrics --------------------------------------------------------------------------


def ece(p: np.ndarray, y: np.ndarray, bins: int = ECE_BINS) -> float:
    """Expected calibration error with equal-mass bins."""
    n = len(p)
    if n == 0:
        return float("nan")
    order = np.argsort(p, kind="stable")
    total = 0.0
    for chunk in np.array_split(order, min(bins, n)):
        if len(chunk):
            total += len(chunk) / n * abs(float(p[chunk].mean()) - float(y[chunk].mean()))
    return total


def _per_point(r: ModelRecords) -> dict[str, np.ndarray]:
    nr = np.asarray(r.name_rank)
    er = np.asarray(r.exact_rank)
    p = np.asarray(r.p_top, dtype=float)
    y = np.asarray(r.hit_top, dtype=float)
    out = {
        "name_top1": (nr == 1).astype(float),
        "name_top3": ((nr >= 1) & (nr <= 3)).astype(float),
        "name_mrr": np.where(nr > 0, 1.0 / np.maximum(nr, 1), 0.0),
        "exact_top1": (er == 1).astype(float),
        "exact_top3": ((er >= 1) & (er <= 3)).astype(float),
        "exact_mrr": np.where(er > 0, 1.0 / np.maximum(er, 1), 0.0),
        "brier": (p - y) ** 2,
    }
    for t in THRESHOLDS:
        out[f"coverage@{t}"] = (p >= t).astype(float)
    return out


@dataclass
class Metric:
    value: float
    lo: float
    hi: float

    def to_json(self) -> dict[str, float]:
        return {"value": self.value, "ci95_lo": self.lo, "ci95_hi": self.hi}


def summarise(
    rec: Records,
    mask: np.ndarray | None = None,
    resamples: int = 1000,
    seed: int = 0,
) -> dict[str, dict[str, Any]]:
    """Metrics with repo-bootstrap 95% CIs for each model, over ``mask``."""
    repos = np.asarray(rec.repo)
    if mask is None:
        mask = np.ones(len(repos), dtype=bool)
    repos = repos[mask]
    uniq, inv = np.unique(repos, return_inverse=True)
    n_repo = len(uniq)
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n_repo, size=(resamples, n_repo)) if n_repo else np.zeros((0, 0), int)
    weights = np.stack([np.bincount(d, minlength=n_repo) for d in draws]) if n_repo else draws
    count = np.bincount(inv, minlength=n_repo).astype(float)
    out: dict[str, dict[str, Any]] = {}
    for name, r in rec.models.items():
        pts = {k: v[mask] for k, v in _per_point(r).items()}
        p = np.asarray(r.p_top, dtype=float)[mask]
        y = np.asarray(r.hit_top, dtype=float)[mask]
        res: dict[str, Any] = {"points": int(mask.sum()), "repos": n_repo}
        calls = 1.0 - np.asarray(rec.is_end, dtype=float)[mask]
        hit = np.asarray(rec.in_candidates, dtype=float)[mask]
        c_sums = np.bincount(inv, weights=hit, minlength=n_repo)
        c_den = np.bincount(inv, weights=calls, minlength=n_repo)
        if n_repo:
            boot = (weights @ c_sums) / np.maximum(weights @ c_den, 1)
            c_lo, c_hi = np.percentile(boot, [2.5, 97.5])
        else:
            c_lo = c_hi = float("nan")
        res["args_ceiling"] = Metric(
            float(hit.sum() / calls.sum()) if calls.sum() else float("nan"),
            float(c_lo),
            float(c_hi),
        )
        for key, v in pts.items():
            sums = np.bincount(inv, weights=v, minlength=n_repo)
            value = float(v.mean()) if len(v) else float("nan")
            if n_repo:
                boot = (weights @ sums) / np.maximum(weights @ count, 1)
                lo, hi = np.percentile(boot, [2.5, 97.5])
            else:
                lo = hi = float("nan")
            res[key] = Metric(value, float(lo), float(hi))
        for t in THRESHOLDS:
            sel = p >= t
            res[f"precision@{t}"] = float(y[sel].mean()) if sel.any() else float("nan")
        # ECE with the same repo resamples
        idx_by_repo = [np.flatnonzero(inv == j) for j in range(n_repo)]
        boots = []
        for d in draws:
            idx = np.concatenate([idx_by_repo[j] for j in d]) if n_repo else np.array([], int)
            boots.append(ece(p[idx], y[idx]))
        e_lo, e_hi = np.percentile(boots, [2.5, 97.5]) if boots else (float("nan"),) * 2
        res["ece"] = Metric(ece(p, y), float(e_lo), float(e_hi))
        lat = np.asarray(r.latency_s)[mask] * 1000
        res["latency_ms_p50"] = float(np.percentile(lat, 50)) if len(lat) else float("nan")
        res["latency_ms_p99"] = float(np.percentile(lat, 99)) if len(lat) else float("nan")
        out[name] = res
    return out


def non_overlapping(a: Metric, b: Metric) -> bool:
    """``a``'s CI lies entirely above ``b``'s."""
    return a.lo > b.hi
