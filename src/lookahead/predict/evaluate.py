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

With ``calibrators`` (model name -> :class:`Calibrator`), each model's
candidate probabilities are mapped through its isotonic calibrator, as the
runtime does; raw and calibrated probabilities are both recorded.

Metrics: name top-1/top-3/MRR, exact-call top-1/top-3/MRR (MRR over the
top-``k`` list, 0 beyond it), coverage and precision of the top candidate at
confidence thresholds, ECE (15 equal-mass bins) and Brier score of the top
candidate's probability (``ece``, ``brier``) and of every returned
candidate (``ece_all``, ``brier_all``: what the EV gate consumes), raw
(``*_raw``) and calibrated, p50/p99 latency. 95% CIs come from a bootstrap
over **repos**: 1,000 resamples of repos with replacement, each
recomputing the metric from the resampled repos' points.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from lookahead.clock import Clock, MonotonicClock
from lookahead.predict.calibrate import Calibrator
from lookahead.predict.events import CLASSES, END, Seq
from lookahead.predict.features import SessionState
from lookahead.predict.runtime import ArgsModel, NameModel, calibrate, combine

THRESHOLDS = (0.3, 0.5, 0.7, 0.9)
ECE_BINS = 15


@dataclass
class ModelRecords:
    name: str
    name_rank: list[int] = field(default_factory=list)  # 1-based; 0 = not ranked
    exact_rank: list[int] = field(default_factory=list)  # 1..k; 0 = not in top-k
    p_top: list[float] = field(default_factory=list)
    p_top_raw: list[float] = field(default_factory=list)
    hit_top: list[int] = field(default_factory=list)
    latency_s: list[float] = field(default_factory=list)
    # every returned candidate: point index, raw and calibrated p, hit
    cand_point: list[int] = field(default_factory=list)
    cand_p: list[float] = field(default_factory=list)
    cand_p_raw: list[float] = field(default_factory=list)
    cand_hit: list[int] = field(default_factory=list)
    #: top name class and its probability (name-level calibration)
    true_class: list[int] = field(default_factory=list)


@dataclass
class Records:
    repo: list[str] = field(default_factory=list)
    source: list[str] = field(default_factory=list)
    agent: list[str] = field(default_factory=list)
    session: list[int] = field(default_factory=list)  # index into the sorted seqs
    event: list[int] = field(default_factory=list)  # index of the step's first event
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
    calibrators: dict[str, Calibrator] | None = None,
) -> Records:
    """Replay ``seqs`` causally through every model (sorted by session id;
    ``Records.session`` indexes that order)."""
    clk = clock or MonotonicClock()
    cals = calibrators or {}
    rec = Records(models={m.name: ModelRecords(m.name) for m in models})
    for n_seq, seq in enumerate(sorted(seqs, key=lambda s: s.session_id)):
        state_agent = seq.agent
        state = SessionState(agent_code=args.agent_code(state_agent))
        for i, step_events in seq.targets():
            assert len(state.calls) == i
            truth_tools = {c.tool for c in step_events}
            truth_sigs = {c.sig for c in step_events if not c.is_end}
            point = len(rec.repo)
            rec.repo.append(seq.repo_id)
            rec.source.append(seq.source)
            rec.agent.append(seq.agent)
            rec.session.append(n_seq)
            rec.event.append(i)
            rec.is_end.append(int(END in truth_tools))
            args_for = _cached_args(args, state, state_agent)
            first = step_events[0]
            rec.in_candidates.append(
                int(not first.is_end and any(c.sig in truth_sigs for c, _ in args_for(first.tool)))
            )

            for m in models:
                t0 = clk.monotonic()
                dist = m.dist(state)
                cands = calibrate(
                    combine(dist, args_for, k, top_names), cals.get(m.name), seq.agent
                )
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
                r.p_top_raw.append(
                    (cands[0].p_raw if cands[0].p_raw >= 0 else cands[0].p) if cands else 0.0
                )
                r.hit_top.append(int(bool(cands) and cands[0].sig in truth_sigs))
                r.latency_s.append(dt)
                r.true_class.append(CLASSES.index(first.tool))
                for cd in cands:
                    r.cand_point.append(point)
                    r.cand_p.append(cd.p)
                    r.cand_p_raw.append(cd.p_raw if cd.p_raw >= 0 else cd.p)
                    r.cand_hit.append(int(cd.sig in truth_sigs))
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


def reliability_bins(
    p: np.ndarray, y: np.ndarray, bins: int = ECE_BINS
) -> list[tuple[float, float, int]]:
    """``(mean p, hit rate, n)`` per equal-mass bin (reliability diagram)."""
    order = np.argsort(p, kind="stable")
    out = []
    for chunk in np.array_split(order, min(bins, max(len(p), 1))):
        if len(chunk):
            out.append((float(p[chunk].mean()), float(y[chunk].mean()), len(chunk)))
    return out


def _boot_ece(
    p: np.ndarray, y: np.ndarray, repo_of: np.ndarray, weights: np.ndarray, n_repo: int
) -> Metric:
    """ECE with a bootstrap over repos (``repo_of``: repo index of each item,
    ``weights``: resamples x repos counts). Items keep the equal-mass bin
    they have in the full sample, so a resample is a weighted sum of per-repo
    bin totals (exact for the point estimate)."""
    n = len(p)
    if n == 0 or n_repo == 0:
        return Metric(float("nan"), float("nan"), float("nan"))
    order = np.argsort(p, kind="stable")
    nb = min(ECE_BINS, n)
    bin_of = np.empty(n, dtype=int)
    for b, chunk in enumerate(np.array_split(order, nb)):
        bin_of[chunk] = b
    key = repo_of * nb + bin_of
    size = n_repo * nb
    s_n = np.bincount(key, minlength=size).reshape(n_repo, nb).astype(float)
    s_p = np.bincount(key, weights=p, minlength=size).reshape(n_repo, nb)
    s_y = np.bincount(key, weights=y, minlength=size).reshape(n_repo, nb)
    tot = weights @ s_n
    boot = np.abs(weights @ s_p - weights @ s_y).sum(axis=1) / np.maximum(tot.sum(axis=1), 1)
    lo, hi = np.percentile(boot, [2.5, 97.5])
    return Metric(ece(p, y), float(lo), float(hi))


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
        "brier_raw": (np.asarray(r.p_top_raw, dtype=float) - y) ** 2,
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
        # ECE with the same repo resamples: top candidate, then every candidate
        p_raw = np.asarray(r.p_top_raw, dtype=float)[mask]
        res["ece"] = _boot_ece(p, y, inv, weights, n_repo)
        res["ece_raw"] = _boot_ece(p_raw, y, inv, weights, n_repo)
        point_repo = np.full(len(mask), -1)
        point_repo[mask] = inv
        cp = np.asarray(r.cand_point, dtype=int)
        keep = mask[cp] if len(cp) else np.zeros(0, bool)
        c_repo = point_repo[cp[keep]] if len(cp) else np.zeros(0, int)
        c_p = np.asarray(r.cand_p, dtype=float)[keep] if len(cp) else np.zeros(0)
        c_raw = np.asarray(r.cand_p_raw, dtype=float)[keep] if len(cp) else np.zeros(0)
        c_y = np.asarray(r.cand_hit, dtype=float)[keep] if len(cp) else np.zeros(0)
        res["ece_all"] = _boot_ece(c_p, c_y, c_repo, weights, n_repo)
        res["ece_all_raw"] = _boot_ece(c_raw, c_y, c_repo, weights, n_repo)
        res["brier_all"] = float(((c_p - c_y) ** 2).mean()) if len(c_p) else float("nan")
        res["brier_all_raw"] = float(((c_raw - c_y) ** 2).mean()) if len(c_p) else float("nan")
        res["candidates"] = len(c_p)
        lat = np.asarray(r.latency_s)[mask] * 1000
        res["latency_ms_p50"] = float(np.percentile(lat, 50)) if len(lat) else float("nan")
        res["latency_ms_p99"] = float(np.percentile(lat, 99)) if len(lat) else float("nan")
        out[name] = res
    return out


def non_overlapping(a: Metric, b: Metric) -> bool:
    """``a``'s CI lies entirely above ``b``'s."""
    return a.lo > b.hi
