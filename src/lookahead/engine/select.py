"""Candidate selection under budget (PRD 9.4, ADR 0006).

Choose the subset of admitted candidates with the largest total EV such
that the number of jobs fits the free concurrency slots, their expected
CPU-seconds fit the remaining CPU budget, and per-upstream call counts fit
the remaining speculative tokens: a 0/1 knapsack. Up to ``EXACT_MAX``
candidates it is solved exactly by enumeration; beyond that, greedily by EV
per unit of the scarcest resource.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations

EXACT_MAX = 12


@dataclass(frozen=True)
class Item:
    key: str
    ev: float
    cpu_s: float = 0.0
    upstream: str = "local"


@dataclass(frozen=True)
class Budget:
    slots: int
    cpu_s: float
    tokens: Mapping[str, float]  # remaining speculative calls per upstream; missing = unlimited


def feasible(items: Sequence[Item], b: Budget) -> bool:
    if len(items) > b.slots:
        return False
    if sum(i.cpu_s for i in items) > b.cpu_s + 1e-12:
        return False
    per = Counter(i.upstream for i in items)
    return all(n <= b.tokens.get(u, float("inf")) for u, n in per.items())


def select(items: Sequence[Item], b: Budget) -> list[Item]:
    pos = [i for i in items if i.ev > 0]
    if b.slots <= 0 or not pos:
        return []
    if len(pos) <= EXACT_MAX:
        best: tuple[float, tuple[Item, ...]] = (0.0, ())
        for r in range(1, min(len(pos), b.slots) + 1):
            for combo in combinations(pos, r):
                if feasible(combo, b):
                    v = sum(i.ev for i in combo)
                    if v > best[0] + 1e-15:
                        best = (v, combo)
        return sorted(best[1], key=lambda i: -i.ev)
    cpu_scale = max(b.cpu_s, 1e-9)

    def density(i: Item) -> float:
        return i.ev / max(1.0 / b.slots, i.cpu_s / cpu_scale)

    out: list[Item] = []
    for i in sorted(pos, key=density, reverse=True):
        if feasible([*out, i], b):
            out.append(i)
    return out
