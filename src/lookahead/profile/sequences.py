"""Next-tool predictability statistics (PRD 6.5, F4 and F5).

``H(next | last k)`` is the plug-in (maximum-likelihood) conditional
entropy in bits over every position of every session, with the first ``k``
positions padded by a begin-of-session marker so each call counts once for
every ``k``. The plug-in estimator is biased low when contexts are many and
counts small; :func:`entropy_profile` reports the number of distinct
contexts and events next to each value so the bias can be judged, and the
Miller-Madow corrected value as well.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

BOS = "<s>"


@dataclass(frozen=True, slots=True)
class EntropyPoint:
    k: int
    bits: float
    bits_miller_madow: float
    events: int
    contexts: int


def entropy_profile(
    sequences: Iterable[Sequence[str]], ks: Sequence[int] = (0, 1, 2, 3, 4)
) -> list[EntropyPoint]:
    """``H(next | last k)`` for each ``k`` in one pass over ``sequences``."""
    joint: dict[int, Counter[tuple[str, ...]]] = {k: Counter() for k in ks}
    kmax = max(ks) if ks else 0
    events = 0
    for seq in sequences:
        padded = [BOS] * kmax + list(seq)
        for i in range(kmax, len(padded)):
            events += 1
            for k in ks:
                joint[k][tuple(padded[i - k : i + 1])] += 1
    out = []
    for k in ks:
        ctx: Counter[tuple[str, ...]] = Counter()
        for key, c in joint[k].items():
            ctx[key[:-1]] += c
        h = 0.0
        for key, c in joint[k].items():
            h -= c / events * math.log2(c / ctx[key[:-1]])
        # Miller-Madow: add (bins - 1) / (2N ln 2) per context, weighted by p(context)
        nonzero: Counter[tuple[str, ...]] = Counter(key[:-1] for key in joint[k])
        mm = sum((nonzero[x] - 1) / (2 * events * math.log(2)) for x in ctx) if events else 0.0
        out.append(
            EntropyPoint(
                k=k,
                bits=h if events else 0.0,
                bits_miller_madow=(h + mm) if events else 0.0,
                events=events,
                contexts=len(ctx),
            )
        )
    return out


def transitions(sequences: Iterable[Sequence[str]]) -> Counter[tuple[str, str]]:
    """Counts of consecutive (tool, next tool) pairs within sessions."""
    out: Counter[tuple[str, str]] = Counter()
    for seq in sequences:
        for a, b in itertools.pairwise(seq):
            out[(a, b)] += 1
    return out


def row_normalised(counts: Counter[tuple[str, str]], labels: Sequence[str]) -> list[list[float]]:
    """P(next = column | current = row); rows with no data are all zero."""
    idx = {lab: i for i, lab in enumerate(labels)}
    m = [[0.0] * len(labels) for _ in labels]
    for (a, b), c in counts.items():
        if a in idx and b in idx:
            m[idx[a]][idx[b]] += c
    for row in m:
        s = sum(row)
        if s:
            row[:] = [v / s for v in row]
    return m
