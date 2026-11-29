"""MIX: online mixture of tool-name experts (PRD 8.2), like a tournament
branch predictor.

``P(tool) = sum_k w_k P_k(tool)`` over experts (M1 per-user online, M2,
M4). After each prediction point the weights take a **Hedge** step on log
loss, ``w_k <- w_k * exp(-eta * loss_k)`` with ``loss_k = -log P_k(true)``
(clipped at ``-log 1e-4``), then a **fixed-share** mix ``w <- (1 - alpha) w
+ alpha * prior``, which keeps every expert alive so the mixture can switch
back when a user's behaviour changes. Weights are kept per **user key**
(the agent code at run time), so MIX adapts to each user without
retraining. ``eta``, ``alpha`` and the starting ``prior`` are chosen on
validation repos (:func:`tune`).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

LOSS_FLOOR = 1e-4
ETAS = (0.05, 0.1, 0.2, 0.5, 1.0)
ALPHAS = (0.0, 0.01, 0.05, 0.2)


def hedge_step(
    w: np.ndarray, p_true: np.ndarray, eta: float, alpha: float, prior: np.ndarray
) -> np.ndarray:
    loss = -np.log(np.maximum(p_true, LOSS_FLOOR))
    w = w * np.exp(-eta * (loss - loss.min()))
    w = w / w.sum()
    out: np.ndarray = (1 - alpha) * w + alpha * prior
    return out


@dataclass
class HedgeState:
    eta: float
    alpha: float
    prior: np.ndarray
    weights: dict[int, np.ndarray] = field(default_factory=dict)

    def get(self, key: int) -> np.ndarray:
        if key not in self.weights:
            self.weights[key] = self.prior.copy()
        return self.weights[key]

    def update(self, key: int, p_true: np.ndarray) -> None:
        self.weights[key] = hedge_step(self.get(key), p_true, self.eta, self.alpha, self.prior)


def replay_loss(
    dists: np.ndarray,
    y: np.ndarray,
    keys: Sequence[int],
    eta: float,
    alpha: float,
    prior: np.ndarray,
) -> tuple[float, np.ndarray]:
    """Mean log loss of the mixture over points in order (``dists``: N x K x
    V) and the mean of the final per-key weights."""
    st = HedgeState(eta, alpha, prior)
    total = 0.0
    for i in range(len(y)):
        w = st.get(int(keys[i]))
        p_true = dists[i, :, y[i]]
        total -= math.log(max(float(w @ p_true), 1e-12))
        st.update(int(keys[i]), p_true)
    final = np.mean(list(st.weights.values()), axis=0) if st.weights else prior
    return total / max(len(y), 1), final


@dataclass
class Tuned:
    eta: float
    alpha: float
    prior: list[float]
    val_nll: float
    grid: list[dict[str, float]]


def tune(
    dists: np.ndarray,
    y: np.ndarray,
    keys: Sequence[int],
    etas: Sequence[float] = ETAS,
    alphas: Sequence[float] = ALPHAS,
) -> Tuned:
    """Grid search on validation points. The prior is the mean final weight
    of a first uniform-prior run with the best setting."""
    k = dists.shape[1]
    uniform = np.full(k, 1.0 / k)
    grid = []
    best: tuple[float, float, float] | None = None
    for eta, alpha in itertools.product(etas, alphas):
        loss, _ = replay_loss(dists, y, keys, eta, alpha, uniform)
        grid.append({"eta": eta, "alpha": alpha, "val_nll": loss})
        if best is None or loss < best[0]:
            best = (loss, eta, alpha)
    assert best is not None
    _, eta, alpha = best
    _, final = replay_loss(dists, y, keys, eta, alpha, uniform)
    prior = np.maximum(final, 1e-3)
    prior = prior / prior.sum()
    loss, _ = replay_loss(dists, y, keys, eta, alpha, prior)
    return Tuned(eta, alpha, [float(v) for v in prior], loss, grid)
