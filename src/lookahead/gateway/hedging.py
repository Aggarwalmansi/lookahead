"""Hedged requests and retries for idempotent calls (PRD 10.4).

* **Hedging** (Dean and Barroso): if an E0/E2 call has not answered within
  that tool's p95 latency, send a duplicate. The first answer wins and the
  other is cancelled.
* **Retry**: on a transport failure (never on a tool's own error result), at
  most 3 tries, with exponential backoff and full jitter, for idempotent
  calls only.

Both take an injected ``sleep`` and ``rng``, so tests run on virtual time.
"""

from __future__ import annotations

import asyncio
import random
from collections import deque
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


class LatencyTracker:
    """p95 of the last ``window`` latencies per key; ``None`` until ``min_n`` seen."""

    def __init__(self, window: int = 200, min_n: int = 20) -> None:
        self.window = window
        self.min_n = min_n
        self._d: dict[str, deque[float]] = {}

    def observe(self, key: str, seconds: float) -> None:
        self._d.setdefault(key, deque(maxlen=self.window)).append(seconds)

    def p95(self, key: str) -> float | None:
        xs = self._d.get(key)
        if xs is None or len(xs) < self.min_n:
            return None
        s = sorted(xs)
        return s[min(len(s) - 1, int(0.95 * len(s)))]


async def hedged(
    make: Callable[[], Awaitable[T]],
    after_s: float | None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[T, bool]:
    """Run ``make()``; if it is not done after ``after_s``, race a second copy.

    Returns ``(result, hedged)``.
    """
    first = asyncio.ensure_future(make())
    if after_s is None:
        return await first, False
    timer = asyncio.ensure_future(sleep(after_s))
    await asyncio.wait([first, timer], return_when=asyncio.FIRST_COMPLETED)
    if first.done():
        timer.cancel()
        return first.result(), False
    second = asyncio.ensure_future(make())
    await asyncio.wait([first, second], return_when=asyncio.FIRST_COMPLETED)
    winner, loser = (first, second) if first.done() else (second, first)
    loser.cancel()
    return winner.result(), True


class TransportError(RuntimeError):
    """The upstream could not be reached or died; safe to retry if idempotent."""


async def with_retries(
    make: Callable[[], Awaitable[T]],
    idempotent: bool,
    tries: int = 3,
    base_s: float = 0.1,
    cap_s: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: random.Random | None = None,
    retry_after: Callable[[BaseException], float | None] = lambda e: None,
) -> T:
    r = rng or random.Random()
    for attempt in range(tries):
        try:
            return await make()
        except TransportError as e:
            if not idempotent or attempt == tries - 1:
                raise
            wait = retry_after(e)
            if wait is None:
                wait = r.uniform(0, min(cap_s, base_s * 2**attempt))  # full jitter
            await sleep(wait)
    raise AssertionError("unreachable")
