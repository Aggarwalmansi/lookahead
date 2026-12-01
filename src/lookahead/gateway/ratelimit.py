"""Async token bucket per upstream (PRD 10.4).

Real calls wait for a token and are never dropped. Speculative calls may
use only a reserved fraction (default 20%) of the bucket, and never wait.
Built on :class:`lookahead.engine.scheduler.TokenBucket`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from lookahead.engine.scheduler import TokenBucket


async def acquire_real(
    bucket: TokenBucket, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> float:
    """Wait for a token for a real call; returns the seconds waited (virtual or real)."""
    waited = 0.0
    while not bucket.take(real=True):
        need = (1.0 - bucket.available(real=True)) / max(bucket.rate, 1e-9)
        step = max(0.001, need)
        await sleep(step)
        waited += step
    return waited
