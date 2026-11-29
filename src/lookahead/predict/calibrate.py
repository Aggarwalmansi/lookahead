"""Probability calibration (PRD 8.4).

Two steps, both fitted on **validation repos only**:

1. **Temperature scaling** of a name model's logits (M2, M3, M4):
   ``softmax(z / T)`` with the ``T`` that minimises validation log loss
   (golden-section search over ``log T``). It changes confidence, not the
   order of tools.
2. **Isotonic regression** of the final candidate probability
   ``P(call) = P(tool) * P(args | tool)`` against "this candidate was the
   real call", by pool-adjacent-violators (PAV) on validation candidates.
   One map per **(agent, rank)** with rank in {1, 2, 3+}: at the same raw
   probability the top candidate is right far more often than the fourth
   one, and agents differ a lot in how predictable their arguments are;
   both are known at run time. A key with fewer than ``min_points``
   validation candidates falls back to the pooled map of its rank, then to
   the pooled map of all ranks. Each calibrated probability is capped at
   the one ranked above it, so the ranker's order is kept.

Metrics live in :mod:`lookahead.predict.evaluate` (ECE with 15 equal-mass
bins, Brier, reliability bins).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

EPS = 1e-12


def softmax_rows(z: np.ndarray, t: float = 1.0) -> np.ndarray:
    z = np.asarray(z, dtype=np.float64) / t
    z = z - z.max(axis=-1, keepdims=True)
    e = np.exp(z)
    out: np.ndarray = e / e.sum(axis=-1, keepdims=True)
    return out


def nll(z: np.ndarray, y: np.ndarray, t: float) -> float:
    p = softmax_rows(z, t)
    return float(-np.log(np.maximum(p[np.arange(len(y)), y], EPS)).mean())


def fit_temperature(
    z: np.ndarray, y: np.ndarray, lo: float = 0.05, hi: float = 20.0, iters: int = 60
) -> float:
    """``T`` minimising the mean log loss of ``softmax(z / T)``."""
    if len(y) == 0:
        return 1.0
    a, b = math.log(lo), math.log(hi)
    g = (math.sqrt(5) - 1) / 2
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = nll(z, y, math.exp(c)), nll(z, y, math.exp(d))
    for _ in range(iters):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = nll(z, y, math.exp(c))
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = nll(z, y, math.exp(d))
    return math.exp((a + b) / 2)


@dataclass
class Isotonic:
    """Monotone map fitted by PAV; linear interpolation between block means."""

    x: list[float] = field(default_factory=lambda: [0.0, 1.0])
    y: list[float] = field(default_factory=lambda: [0.0, 1.0])

    @classmethod
    def fit(cls, p: Sequence[float] | np.ndarray, hit: Sequence[float] | np.ndarray) -> Isotonic:
        p = np.asarray(p, dtype=np.float64)
        hit = np.asarray(hit, dtype=np.float64)
        if len(p) == 0:
            return cls()
        ux, inv = np.unique(p, return_inverse=True)
        w = np.bincount(inv).astype(np.float64)
        s = np.bincount(inv, weights=hit)
        # PAV over the unique values (already sorted)
        bx: list[float] = []  # weighted sum of x in the block
        bs: list[float] = []  # sum of hits
        bw: list[float] = []  # weight
        for xi, si, wi in zip(ux * w, s, w, strict=True):
            bx.append(float(xi))
            bs.append(float(si))
            bw.append(float(wi))
            while len(bs) > 1 and bs[-2] / bw[-2] >= bs[-1] / bw[-1]:
                x2, s2, w2 = bx.pop(), bs.pop(), bw.pop()
                bx[-1] += x2
                bs[-1] += s2
                bw[-1] += w2
        xs = [x / w for x, w in zip(bx, bw, strict=True)]
        ys = [s / w for s, w in zip(bs, bw, strict=True)]
        if len(xs) == 1:
            xs, ys = [xs[0], xs[0] + 1e-9], [ys[0], ys[0]]
        return cls(xs, ys)

    def __call__(self, p: float) -> float:
        return float(np.interp(p, self.x, self.y))

    def batch(self, p: np.ndarray) -> np.ndarray:
        out: np.ndarray = np.interp(np.asarray(p, dtype=np.float64), self.x, self.y)
        return out

    def to_json(self) -> dict[str, list[float]]:
        return {"x": self.x, "y": self.y}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Isotonic:
        return cls([float(v) for v in d["x"]], [float(v) for v in d["y"]])


RANKS = (1, 2, 3)  # 3 = third and lower


def rank_bucket(rank: int) -> int:
    return min(max(rank, 1), RANKS[-1])


@dataclass
class Calibrator:
    """Isotonic maps of the final candidate probability keyed
    ``"agent|rank"``, ``"*|rank"`` (pooled per rank) and ``"*"``."""

    maps: dict[str, Isotonic] = field(default_factory=lambda: {"*": Isotonic()})
    min_points: int = 2000

    @classmethod
    def fit(
        cls,
        p: Sequence[float] | np.ndarray,
        hit: Sequence[float] | np.ndarray,
        agents: Sequence[str],
        ranks: Sequence[int] | np.ndarray | None = None,
        min_points: int = 2000,
    ) -> Calibrator:
        p = np.asarray(p, dtype=np.float64)
        hit = np.asarray(hit, dtype=np.float64)
        ag = np.asarray(agents)
        rk = np.ones(len(p), dtype=int) if ranks is None else np.minimum(np.asarray(ranks), 3)
        maps = {"*": Isotonic.fit(p, hit)}
        for r in RANKS:
            sel_r = rk == r
            if int(sel_r.sum()) >= min_points:
                maps[f"*|{r}"] = Isotonic.fit(p[sel_r], hit[sel_r])
            for a in sorted(set(ag[sel_r].tolist())):
                sel = sel_r & (ag == a)
                if int(sel.sum()) >= min_points:
                    maps[f"{a}|{r}"] = Isotonic.fit(p[sel], hit[sel])
        return cls(maps, min_points)

    def map_for(self, agent: str, rank: int = 1) -> Isotonic:
        r = rank_bucket(rank)
        return self.maps.get(f"{agent}|{r}") or self.maps.get(f"*|{r}") or self.maps["*"]

    def __call__(self, p: float, agent: str, rank: int = 1) -> float:
        return self.map_for(agent, rank)(p)

    def apply(self, ps: Sequence[float], agent: str) -> list[float]:
        """Calibrate a ranked list (highest raw first), keeping its order."""
        out: list[float] = []
        cap = 1.0
        for r, p in enumerate(ps, 1):
            cap = min(cap, self(p, agent, r))
            out.append(cap)
        return out

    def to_json(self) -> dict[str, Any]:
        return {
            "min_points": self.min_points,
            "maps": {k: m.to_json() for k, m in sorted(self.maps.items())},
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Calibrator:
        return cls({k: Isotonic.from_json(m) for k, m in d["maps"].items()}, int(d["min_points"]))
