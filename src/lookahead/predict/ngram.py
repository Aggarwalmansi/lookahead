"""Tool-name models M0 and M1 (PRD 8.2).

* **M0**: global frequency prior over the next tool (a static predictor).
* **M1**: n-gram over canonical tools with **interpolated Kneser-Ney**
  smoothing, contexts of 1..``order`` previous tools. The highest order uses
  raw counts; lower orders use continuation counts (the number of distinct
  tokens seen before an n-gram), with absolute discount ``D``; the base
  distribution is interpolated with uniform. Counts are dicts, so the model
  updates online after every observed call, as a two-level adaptive branch
  predictor updates its pattern table.

Both return a probability vector over :data:`~lookahead.predict.events.CLASSES`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from lookahead.predict.events import BOS, CLASSES

V = len(CLASSES)


class FrequencyModel:
    """M0: P(next tool) = training frequency, add-one smoothed."""

    name = "M0"

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    def fit(self, sequences: Iterable[Sequence[str]], targets_only: bool = False) -> None:
        for seq in sequences:
            self.counts.update(seq)

    def update(self, token: str) -> None:
        pass  # static by definition

    def predict(self, history: Sequence[str]) -> list[float]:
        total = sum(self.counts.values()) + V
        return [(self.counts[c] + 1) / total for c in CLASSES]


class KneserNey:
    """M1: interpolated Kneser-Ney n-gram over tool tokens."""

    name = "M1"

    def __init__(self, order: int = 4, discount: float = 0.75) -> None:
        if order < 1:
            raise ValueError("order must be >= 1")
        self.n = order + 1  # n-gram length = context + 1
        self.d = discount
        # tables[m]: counts of m-grams (raw for m == n, continuation otherwise)
        self.tables: list[Counter[tuple[str, ...]]] = [Counter() for _ in range(self.n + 1)]
        self.ctx_total: list[Counter[tuple[str, ...]]] = [Counter() for _ in range(self.n + 1)]
        self.ctx_types: list[Counter[tuple[str, ...]]] = [Counter() for _ in range(self.n + 1)]

    # -- counting ---------------------------------------------------------------------

    def _bump(self, m: int, gram: tuple[str, ...]) -> None:
        t = self.tables[m]
        if t[gram] == 0:
            self.ctx_types[m][gram[:-1]] += 1
            if m > 1:  # a new m-gram adds one continuation to its (m-1)-suffix
                self._bump(m - 1, gram[1:])
        t[gram] += 1
        self.ctx_total[m][gram[:-1]] += 1

    def _context(self, history: Sequence[str]) -> tuple[str, ...]:
        k = self.n - 1
        tail = list(history[-k:]) if k else []
        return (*([BOS] * (k - len(tail))), *tail)

    def _observe(self, context: Sequence[str], token: str) -> None:
        gram = (*self._context(context), token)
        t = self.tables[self.n]
        if t[gram] == 0:
            self.ctx_types[self.n][gram[:-1]] += 1
            if self.n > 1:
                self._bump(self.n - 1, gram[1:])
        t[gram] += 1
        self.ctx_total[self.n][gram[:-1]] += 1

    def fit(self, sequences: Iterable[Sequence[str]]) -> None:
        k = self.n - 1
        for seq in sequences:
            ctx: list[str] = [BOS] * k
            for tok in seq:
                self._observe(ctx, tok)
                if k:
                    ctx = [*ctx[1:], tok]

    def update_seq(self, history: Sequence[str], token: str) -> None:
        """Online update: ``token`` followed ``history``."""
        self._observe(history, token)

    # -- prediction -------------------------------------------------------------------

    def predict(self, history: Sequence[str]) -> list[float]:
        ctx_full = self._context(history)
        p = [1.0 / V] * V
        for m in range(1, self.n + 1):
            ctx = tuple(ctx_full[len(ctx_full) - (m - 1) :]) if m > 1 else ()
            total = self.ctx_total[m][ctx]
            if total == 0:
                continue
            table = self.tables[m]
            lam = self.d * self.ctx_types[m][ctx] / total
            p = [
                max(table[(*ctx, c)] - self.d, 0.0) / total + lam * p[i]
                for i, c in enumerate(CLASSES)
            ]
        s = sum(p)
        return [x / s for x in p]
