"""M4: hashed-history perceptron predictor (PRD 8.2), after Jimenez & Lin's
perceptron branch predictor, extended to many classes.

**Inputs** are the last :data:`H` event codes (``2 * tool + error bit``,
:attr:`~lookahead.predict.events.Call.code`) and the agent code, like a
global history register plus a thread id. Each input pattern selects one
weight per class through a fixed multiplicative hash into a table of
``2 ** bits`` rows:

* position ``j`` holds event ``e_j`` (``j = 1..H``);
* the pair ``(e_1, e_2)`` and triple ``(e_1, e_2, e_3)`` (path history);
* the agent, and ``(agent, e_1)``.

The score of class ``c`` is ``bias[c] + sum_i W[c, idx_i]``. Weights are
saturating integers in ``[-128, 127]`` (8 bits, so a hardware version is a
small SRAM plus an adder tree). **Training** is the perceptron rule with
Jimenez's margin threshold ``theta = floor(1.93 * n + 14)`` for ``n``
inputs: if the true class does not win by more than ``theta``, add 1 to its
selected weights and subtract 1 from the strongest wrong class. It runs
online, so M4 keeps learning in deployment.

Probabilities are ``softmax(score / T)``, with ``T`` fitted on validation
repos (:func:`~lookahead.predict.calibrate.fit_temperature`).
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from lookahead.predict.events import BOS_EVENT, CLASSES

H = 8
TABLE_BITS = 12
WMIN, WMAX = -128, 127
N_INPUTS = H + 4
THETA = int(1.93 * N_INPUTS + 14)
_MULT = 0x9E3779B1
V = len(CLASSES)


def _hash(key: int, bits: int) -> int:
    return ((key * _MULT) & 0xFFFFFFFF) >> (32 - bits)


def inputs(codes: Sequence[int], agent: int, bits: int = TABLE_BITS) -> list[int]:
    """Table rows selected by the history ``codes`` (oldest first)."""
    e = [codes[-j] if j <= len(codes) else BOS_EVENT for j in range(1, H + 1)]
    a = min(agent, 63)
    keys = [(1 << 24) | (j << 18) | e[j - 1] for j in range(1, H + 1)]
    keys.append((2 << 24) | (e[0] << 6) | e[1])
    keys.append((3 << 24) | (e[0] << 12) | (e[1] << 6) | e[2])
    keys.append((4 << 24) | a)
    keys.append((5 << 24) | (a << 6) | e[0])
    return [_hash(k, bits) for k in keys]


@dataclass
class Perceptron:
    w: np.ndarray  # (V, 2**bits) int16 holding int8 values
    bias: np.ndarray  # (V,) int16
    bits: int = TABLE_BITS
    temperature: float = 1.0
    online: bool = True

    @classmethod
    def empty(cls, bits: int = TABLE_BITS) -> Perceptron:
        return cls(np.zeros((V, 1 << bits), np.int16), np.zeros(V, np.int16), bits)

    def scores(self, idx: Sequence[int]) -> np.ndarray:
        out: np.ndarray = self.w[:, idx].sum(axis=1, dtype=np.int32) + self.bias
        return out

    def dist(self, idx: Sequence[int]) -> list[float]:
        z = self.scores(idx).astype(np.float64) / self.temperature
        z = z - np.max(z)
        e = np.exp(z)
        return [float(v) for v in e / e.sum()]

    def train_step(self, idx: Sequence[int], target: int) -> bool:
        """One perceptron update; returns whether the prediction was right."""
        s = self.scores(idx)
        right = int(np.argmax(s)) == target
        others = s.copy()
        others[target] = np.iinfo(np.int32).min
        rival = int(np.argmax(others))
        if not right or int(s[target]) - int(s[rival]) <= THETA:
            cols = np.asarray(idx)
            self.w[target, cols] = np.minimum(self.w[target, cols] + 1, WMAX)
            self.w[rival, cols] = np.maximum(self.w[rival, cols] - 1, WMIN)
            self.bias[target] = min(int(self.bias[target]) + 1, WMAX)
            self.bias[rival] = max(int(self.bias[rival]) - 1, WMIN)
        return right

    def fit(
        self,
        sessions: Sequence[tuple[Sequence[int], int]],
        epochs: int = 3,
        seed: int = 0,
    ) -> list[float]:
        """Online passes over ``(event codes, agent code)`` sessions in a
        seeded random order; returns training accuracy per epoch."""
        order = list(range(len(sessions)))
        acc = []
        for ep in range(epochs):
            random.Random(seed + ep).shuffle(order)
            right = total = 0
            for si in order:
                codes, agent = sessions[si]
                for t in range(len(codes)):
                    target = codes[t] >> 1
                    window = codes[max(0, t - H) : t]
                    right += self.train_step(inputs(window, agent, self.bits), target)
                    total += 1
            acc.append(right / max(total, 1))
        return acc

    def to_npz(self) -> dict[str, np.ndarray]:
        return {
            "w": self.w.astype(np.int8),
            "bias": self.bias.astype(np.int8),
            "meta": np.asarray([self.bits, self.temperature], dtype=np.float64),
        }

    @classmethod
    def from_npz(cls, d: dict[str, np.ndarray]) -> Perceptron:
        bits, t = d["meta"]
        return cls(d["w"].astype(np.int16), d["bias"].astype(np.int16), int(bits), float(t))
