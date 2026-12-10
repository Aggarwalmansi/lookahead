"""M4-HW golden model (lookahead.predict.hw_perceptron; PRD 15)."""

from __future__ import annotations

import random

from hypothesis import given
from hypothesis import strategies as st

from lookahead.predict import hw_perceptron as hw
from lookahead.predict.events import CLASSES


def test_sixteen_groups_cover_every_class() -> None:
    assert len(hw.GROUP_OF) == len(CLASSES)
    assert set(hw.GROUP_OF) == set(range(hw.N_GROUPS))
    assert hw.N_BITS == 33
    assert hw.THETA == 77


def test_history_bits_layout() -> None:
    h = hw.history_bits([1, 2, 3], last_failed=True)
    assert h & 0xF == 3  # most recent in the low nibble
    assert (h >> 4) & 0xF == 2
    assert (h >> 8) & 0xF == 1
    assert (h >> 12) & 0xFFFFF == 0  # zeros before the session started
    assert h >> 32 == 1
    nine = hw.history_bits(list(range(9)), last_failed=False)
    assert [(nine >> (4 * j)) & 0xF for j in range(8)] == [8, 7, 6, 5, 4, 3, 2, 1]


@given(st.lists(st.integers(-128, 127), min_size=16 * 34, max_size=16 * 34))
def test_weights_hex_round_trip(vals: list[int]) -> None:
    w = hw.Weights([vals[c * 34 + 1 : (c + 1) * 34] for c in range(16)],
                   [vals[c * 34] for c in range(16)])  # fmt: skip
    assert hw.Weights.from_hex(w.to_hex()) == w


@given(st.integers(0, (1 << 33) - 1), st.integers(0, 15), st.booleans())
def test_record_hex_round_trip(hist: int, actual: int, update: bool) -> None:
    r = hw.Record(hist, actual, update)
    assert hw.parse_record(hw.record_hex(r)) == r


def test_weights_saturate() -> None:
    w = hw.Weights()
    for _ in range(300):
        w.apply((1 << 33) - 1, target=3, rival=5)
    assert set(w.w[3]) == {127}
    assert set(w.w[5]) == {-128}
    assert (w.bias[3], w.bias[5]) == (127, -128)
    s = w.scores((1 << 33) - 1)
    assert s[3] == 34 * 127
    assert s[5] == -34 * 128


def test_decide_ties_and_margin() -> None:
    s = [5] * 16
    out, rival, train = hw.decide(s, actual=0)
    assert out == hw.Output(0, 0)
    assert rival == 1
    assert train
    s = [0] * 16
    s[7], s[2] = 9000, -9000
    out, rival, train = hw.decide(s, actual=7)
    assert out == hw.Output(7, hw.MARGIN_MAX)  # saturated at 12 bits
    assert rival == 0
    assert not train  # right, and by more than THETA


def _reference(records: list[hw.Record], w: hw.Weights) -> list[hw.Output]:
    """Plain immediate-update perceptron, written independently."""
    out = []
    for r in records:
        s = w.scores(r.hist)
        pred = max(range(16), key=lambda c: (s[c], -c))
        second = max(s[c] for c in range(16) if c != pred)
        out.append(hw.Output(pred, min(s[pred] - second, 4095)))
        rival = max((c for c in range(16) if c != r.actual), key=lambda c: (s[c], -c))
        if r.update and (pred != r.actual or s[r.actual] - s[rival] <= 77):
            w.apply(r.hist, r.actual, rival)
    return out


def _records(n: int, seed: int) -> list[hw.Record]:
    rng = random.Random(seed)
    groups: list[int] = []
    out = []
    for _ in range(n):
        g = rng.choice([0, 0, 3, 4, 4, 6, rng.randrange(16)])
        out.append(hw.Record(hw.history_bits(groups, rng.random() < 0.2), g, rng.random() < 0.9))
        groups.append(g)
    return out


def test_lag_zero_is_the_plain_perceptron() -> None:
    recs = _records(400, seed=1)
    assert hw.run(recs, hw.Weights(), lag=0) == _reference(recs, hw.Weights())


def test_pipeline_lag_delays_updates_by_two_records() -> None:
    recs = _records(400, seed=2)
    w = hw.Weights()
    got = hw.run(recs, w, lag=2)
    # By hand: score record k with the weights after records <= k-2.
    w2 = hw.Weights()
    pending: list[tuple[int, int, int] | None] = []
    want = []
    for k, r in enumerate(recs):
        if k >= 2:
            p = pending[k - 2]
            if p is not None:
                w2.apply(*p)
        o, rival, train = hw.decide(w2.scores(r.hist), r.actual)
        want.append(o)
        pending.append((r.hist, r.actual, rival) if r.update and train else None)
    for p in pending[len(recs) - 2 :]:
        if p is not None:
            w2.apply(*p)
    assert got == want
    assert w == w2
    assert got != hw.run(recs, hw.Weights(), lag=0)  # the lag matters


def test_learns_a_repeating_pattern() -> None:
    tools = ["read_file", "edit_file", "run_tests"] * 200
    recs = hw.session_records(tools, [False] * len(tools))
    out = hw.run(recs, hw.Weights())
    tail = out[-100:]
    assert sum(o.pred == r.actual for o, r in zip(tail, recs[-100:], strict=True)) == 100
