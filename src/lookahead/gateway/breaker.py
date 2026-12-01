"""Per-upstream circuit breaker (PRD 10.4): closed -> open after 5
consecutive failures -> half-open (one probe) after 30 s."""

from __future__ import annotations

from enum import StrEnum

from lookahead.clock import Clock


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class Breaker:
    def __init__(self, clock: Clock, threshold: int = 5, cooldown_s: float = 30.0) -> None:
        self.clock = clock
        self.threshold = threshold
        self.cooldown_s = cooldown_s
        self.state = BreakerState.CLOSED
        self.failures = 0
        self._opened_at = 0.0
        self._probing = False

    def allow(self) -> bool:
        if self.state is BreakerState.OPEN:
            if self.clock.monotonic() - self._opened_at >= self.cooldown_s:
                self.state = BreakerState.HALF_OPEN
                self._probing = False
            else:
                return False
        if self.state is BreakerState.HALF_OPEN:
            if self._probing:
                return False
            self._probing = True
        return True

    def success(self) -> None:
        self.state = BreakerState.CLOSED
        self.failures = 0
        self._probing = False

    def failure(self) -> None:
        self.failures += 1
        if self.state is BreakerState.HALF_OPEN or self.failures >= self.threshold:
            self.state = BreakerState.OPEN
            self._opened_at = self.clock.monotonic()
            self._probing = False
