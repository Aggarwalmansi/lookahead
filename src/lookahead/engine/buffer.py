"""Speculative result buffer (PRD 9.2, ADR 0004).

Entries move through::

    PREDICTED -> ISSUED -> IN_FLIGHT -> DONE -> COMMITTED
    ISSUED | IN_FLIGHT | DONE -> SQUASHED   (fence, coherence, timeout, turn end)
    DONE -> EXPIRED                         (TTL: E2 only, 30 s)
    PREDICTED -> SQUASHED                   (dropped before issue)

Any other transition raises :class:`IllegalTransition`. Capacity is
16 entries and 64 MB of results; when full, the oldest ``DONE`` entries
are evicted first (as ``SQUASHED``, reason ``evicted``), then the oldest
not-yet-started ones. Every transition is appended to ``log``.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from lookahead.clock import Clock
from lookahead.engine.coherence import ReadSpec, Stamp
from lookahead.ltf.schema import Effect


class State(StrEnum):
    PREDICTED = "predicted"
    ISSUED = "issued"
    IN_FLIGHT = "in_flight"
    DONE = "done"
    COMMITTED = "committed"
    SQUASHED = "squashed"
    EXPIRED = "expired"


LEGAL: dict[State, frozenset[State]] = {
    State.PREDICTED: frozenset({State.ISSUED, State.SQUASHED}),
    State.ISSUED: frozenset({State.IN_FLIGHT, State.SQUASHED}),
    State.IN_FLIGHT: frozenset({State.DONE, State.SQUASHED}),
    State.DONE: frozenset({State.COMMITTED, State.SQUASHED, State.EXPIRED}),
    State.COMMITTED: frozenset(),
    State.SQUASHED: frozenset(),
    State.EXPIRED: frozenset(),
}
TERMINAL = frozenset({State.COMMITTED, State.SQUASHED, State.EXPIRED})
LIVE = frozenset({State.PREDICTED, State.ISSUED, State.IN_FLIGHT, State.DONE})

#: TTL of a DONE result by class, seconds (``None``: until invalidated).
TTL_S: dict[Effect, float | None] = {
    Effect.LOCAL_READ: None,
    Effect.HERMETIC_COMPUTE: None,
    Effect.NET_READ_TRUSTED: 30.0,
}


class IllegalTransition(RuntimeError):
    pass


@dataclass
class Entry:
    id: int
    args_key: str
    call: Any
    effect: Effect
    predicted_p: float
    ev: float
    spec: ReadSpec
    created_at: float
    state: State = State.PREDICTED
    issued_at: float | None = None
    started_at: float | None = None
    done_at: float | None = None
    stamp: Stamp | None = None
    result: Any = None
    nbytes: int = 0
    cpu_s: float = 0.0
    reason: str = ""
    not_before_ns: int | None = None  # deferred start (racy timestamps)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Transition:
    t: float
    entry: int
    src: State
    dst: State
    reason: str


class SpeculativeBuffer:
    def __init__(
        self,
        clock: Clock,
        max_entries: int = 16,
        max_bytes: int = 64 * 1024**2,
        on_transition: Callable[[Transition], None] | None = None,
    ) -> None:
        self.clock = clock
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._live: OrderedDict[int, Entry] = OrderedDict()
        self._by_key: dict[str, int] = {}
        self._next = 1
        self.log: list[Transition] = []
        self.on_transition = on_transition

    # -- queries --------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._live)

    def __iter__(self) -> Iterator[Entry]:
        return iter(list(self._live.values()))

    def get(self, entry_id: int) -> Entry | None:
        return self._live.get(entry_id)

    def by_key(self, args_key: str) -> Entry | None:
        i = self._by_key.get(args_key)
        return self._live.get(i) if i is not None else None

    @property
    def nbytes(self) -> int:
        return sum(e.nbytes for e in self._live.values())

    def in_state(self, *states: State) -> list[Entry]:
        return [e for e in self._live.values() if e.state in states]

    # -- transitions ----------------------------------------------------------

    def _move(self, e: Entry, dst: State, reason: str = "") -> None:
        if dst not in LEGAL[e.state]:
            raise IllegalTransition(f"entry {e.id}: {e.state} -> {dst}")
        tr = Transition(self.clock.monotonic(), e.id, e.state, dst, reason)
        self.log.append(tr)
        if self.on_transition is not None:
            self.on_transition(tr)
        e.state = dst
        if reason:
            e.reason = reason
        if dst in TERMINAL:
            self._live.pop(e.id, None)
            if self._by_key.get(e.args_key) == e.id:
                del self._by_key[e.args_key]

    def add(
        self,
        args_key: str,
        call: Any,
        effect: Effect,
        p: float,
        ev: float,
        spec: ReadSpec,
    ) -> Entry | None:
        """A new PREDICTED entry; ``None`` if one is already live for the key or
        the buffer is full of entries that cannot be evicted."""
        if args_key in self._by_key:
            return None
        if len(self._live) >= self.max_entries and not self._evict_one():
            return None
        e = Entry(self._next, args_key, call, effect, p, ev, spec, self.clock.monotonic())
        self._next += 1
        self._live[e.id] = e
        self._by_key[args_key] = e.id
        return e

    def _evict_one(self) -> bool:
        for states in ((State.DONE,), (State.PREDICTED, State.ISSUED)):
            for e in self._live.values():
                if e.state in states:
                    self._move(e, State.SQUASHED, "evicted")
                    return True
        return False

    def issue(self, e: Entry) -> None:
        self._move(e, State.ISSUED)
        e.issued_at = self.clock.monotonic()

    def start(self, e: Entry, stamp: Stamp) -> None:
        self._move(e, State.IN_FLIGHT)
        e.started_at = self.clock.monotonic()
        e.stamp = stamp

    def done(self, e: Entry, result: Any, nbytes: int, cpu_s: float) -> None:
        self._move(e, State.DONE)
        e.done_at = self.clock.monotonic()
        e.result, e.nbytes, e.cpu_s = result, nbytes, cpu_s
        while self.nbytes > self.max_bytes:
            victim = next((x for x in self._live.values() if x.state is State.DONE), None)
            if victim is None:
                break
            self._move(victim, State.SQUASHED, "evicted")

    def commit(self, e: Entry) -> None:
        self._move(e, State.COMMITTED)

    def squash(self, e: Entry, reason: str) -> None:
        self._move(e, State.SQUASHED, reason)

    def expire_due(self) -> list[Entry]:
        now = self.clock.monotonic()
        out = []
        for e in self.in_state(State.DONE):
            ttl = TTL_S.get(e.effect)
            if ttl is not None and e.done_at is not None and now - e.done_at > ttl:
                self._move(e, State.EXPIRED, "ttl")
                out.append(e)
        return out

    def squash_all(self, reason: str) -> list[Entry]:
        out = []
        for e in list(self._live.values()):
            if e.state is not State.COMMITTED:
                self._move(e, State.SQUASHED, reason)
                out.append(e)
        return out
