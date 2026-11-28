"""Sweep-line decomposition vs an independent interval-union reference.

The reference computes each component as a set difference of unions
(LLM; TOOL minus LLM; PERMISSION minus both; PROMPT minus all three), which
is the PRD 6.1 definition read directly. It is O(n^2) and shares no code with
the sweep.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.profile.decompose import INVARIANT_TOL_S, Interval, Kind, sweep

Span = tuple[float, float]


def union(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for a, b in sorted(s for s in spans if s[1] > s[0]):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def length(spans: list[Span]) -> float:
    return sum(b - a for a, b in spans)


def clip(spans: list[Span], t0: float, t1: float) -> list[Span]:
    return [(max(a, t0), min(b, t1)) for a, b in spans if min(b, t1) > max(a, t0)]


def reference(ivs: list[Interval], t0: float, t1: float) -> dict[Kind | None, float]:
    order = [Kind.LLM, Kind.TOOL, Kind.HUMAN_PERMISSION, Kind.HUMAN_PROMPT]
    covered: list[Span] = []
    out: dict[Kind | None, float] = {}
    for k in order:
        mine = clip([(i.start, i.end) for i in ivs if i.kind == k], t0, t1)
        before = length(union(covered))
        covered = union(covered + mine)
        out[k] = length(covered) - before
    out[None] = (t1 - t0) - length(covered)
    return out


times = st.integers(0, 400).map(lambda x: x / 4)  # quarter seconds: exact in binary


@st.composite
def timelines(draw: st.DrawFn) -> tuple[list[Interval], float, float]:
    n = draw(st.integers(0, 25))
    ivs = []
    for _ in range(n):
        a, b = sorted((draw(times), draw(times)))
        ivs.append(Interval(a, b, draw(st.sampled_from(list(Kind)))))
    t0, t1 = sorted((draw(times), draw(times)))
    return ivs, t0, t1


@given(timelines())
def test_sweep_matches_reference(tl: tuple[list[Interval], float, float]) -> None:
    ivs, t0, t1 = tl
    got = sweep(ivs, t0, t1)
    want = reference(ivs, t0, t1)
    for k in [*Kind, None]:
        assert got[k] == pytest.approx(want[k], abs=1e-9)
    assert abs(sum(got.values()) - (t1 - t0)) <= INVARIANT_TOL_S
    assert all(v >= 0 for v in got.values())
