"""SRB state machine (PRD 16.1 "State machine"): no illegal transition, bounds hold."""

from __future__ import annotations

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from lookahead.clock import VirtualClock
from lookahead.engine.buffer import LEGAL, IllegalTransition, SpeculativeBuffer, State
from lookahead.engine.coherence import ReadSpec, Stamp
from lookahead.ltf.schema import Effect

STAMP = Stamp((), 0, 0)
ACTIONS = ["issue", "start", "done", "commit", "squash", "expire"]


class BufferMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.clock = VirtualClock()
        self.srb = SpeculativeBuffer(self.clock, max_entries=4, max_bytes=100)
        self.seen: dict[int, State] = {}

    @rule(
        key=st.integers(0, 6), effect=st.sampled_from([Effect.LOCAL_READ, Effect.NET_READ_TRUSTED])
    )
    def add(self, key: int, effect: Effect) -> None:
        e = self.srb.add(f"k{key}", None, effect, 0.5, 1.0, ReadSpec())
        if e is not None:
            self.seen[e.id] = e.state

    @precondition(lambda self: len(self.srb) > 0)
    @rule(i=st.integers(0, 10), action=st.sampled_from(ACTIONS), nbytes=st.integers(0, 80))
    def act(self, i: int, action: str, nbytes: int) -> None:
        e = list(self.srb)[i % len(self.srb)]
        before = e.state
        try:
            if action == "issue":
                self.srb.issue(e)
            elif action == "start":
                self.srb.start(e, STAMP)
            elif action == "done":
                self.srb.done(e, "r", nbytes, 0.0)
            elif action == "commit":
                self.srb.commit(e)
            elif action == "squash":
                self.srb.squash(e, "test")
            else:
                self.clock.advance(31)
                self.srb.expire_due()
                return
        except IllegalTransition:
            assert e.state is before
            return
        assert action != "start" or before is State.ISSUED

    @invariant()
    def legal_log(self) -> None:
        for t in self.srb.log:
            assert t.dst in LEGAL[t.src]

    @invariant()
    def bounds(self) -> None:
        assert len(self.srb) <= 4
        assert self.srb.nbytes <= 100
        keys = [e.args_key for e in self.srb]
        assert len(keys) == len(set(keys))


TestBuffer = BufferMachine.TestCase


def test_illegal_transitions_raise() -> None:
    srb = SpeculativeBuffer(VirtualClock())
    e = srb.add("k", None, Effect.LOCAL_READ, 0.5, 1.0, ReadSpec())
    assert e is not None
    with pytest.raises(IllegalTransition):
        srb.done(e, "x", 1, 0.0)
    srb.issue(e)
    srb.start(e, STAMP)
    srb.done(e, "x", 1, 0.0)
    srb.commit(e)
    assert len(srb) == 0
    with pytest.raises(IllegalTransition):
        srb.squash(e, "late")


def test_eviction_prefers_oldest_done_and_ttl() -> None:
    clock = VirtualClock()
    srb = SpeculativeBuffer(clock, max_entries=2)
    a = srb.add("a", None, Effect.NET_READ_TRUSTED, 0.5, 1.0, ReadSpec())
    b = srb.add("b", None, Effect.LOCAL_READ, 0.5, 1.0, ReadSpec())
    assert a is not None
    assert b is not None
    for e in (a, b):
        srb.issue(e)
    srb.start(a, STAMP)
    srb.done(a, "x", 1, 0.0)
    c = srb.add("c", None, Effect.LOCAL_READ, 0.5, 1.0, ReadSpec())
    assert c is not None
    assert a.state is State.SQUASHED
    assert a.reason == "evicted"
    d = srb.add("d", None, Effect.NET_READ_TRUSTED, 0.5, 1.0, ReadSpec())
    assert d is not None  # evicts the oldest not-yet-started entry (b)
    assert b.state is State.SQUASHED
    srb.issue(d)
    srb.start(d, STAMP)
    srb.done(d, "x", 1, 0.0)
    clock.advance(30.5)
    assert srb.expire_due() == [d]
    assert d.state is State.EXPIRED
    assert srb.add("c", None, Effect.LOCAL_READ, 0.5, 1.0, ReadSpec()) is None  # live key
