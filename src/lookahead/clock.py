"""Clock interface (ADR 0001).

All time in Lookahead goes through a :class:`Clock`. Production uses
:class:`MonotonicClock`; the simulator and tests use :class:`VirtualClock`,
which only moves when told to.
"""

from __future__ import annotations

import time
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Source of time. ``monotonic`` is for durations, ``wall`` for timestamps."""

    def monotonic(self) -> float:
        """Seconds from an arbitrary origin; never goes backwards."""
        ...

    def wall(self) -> float:
        """Seconds since the Unix epoch (UTC)."""
        ...


class MonotonicClock:
    """Real clock backed by :func:`time.monotonic` and :func:`time.time`."""

    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()


class VirtualClock:
    """Deterministic clock for tests and simulation."""

    def __init__(self, start: float = 0.0, wall_origin: float = 0.0) -> None:
        self._now = start
        self._wall_origin = wall_origin - start

    def monotonic(self) -> float:
        return self._now

    def wall(self) -> float:
        return self._wall_origin + self._now

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("VirtualClock cannot go backwards")
        self._now += seconds

    def set(self, t: float) -> None:
        if t < self._now:
            raise ValueError("VirtualClock cannot go backwards")
        self._now = t
