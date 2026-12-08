"""Fallback chain across providers (PRD 13.2).

``FallbackChain.complete(messages)`` tries each ``(provider, model)`` in
order. Providers without a key are skipped. A 429/5xx is retried on the
same model up to ``retries`` times before the chain moves on. Each wait is
the provider's ``retry-after`` when it gives one, else an exponential backoff
capped at ``max_wait_s``. A ``retry-after`` above ``max_wait_s`` moves on at
once. A used-up daily cap moves on at once. The provider and
model that answered are in the returned :class:`Completion`, so a
recording can tell when a task switched models.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from lookahead.agent.llm import (
    Completion,
    DailyCapReached,
    LLMError,
    Message,
    OpenAICompatClient,
    RetryableError,
    Sleep,
)
from lookahead.log import get_logger

log = get_logger(__name__)


class AllProvidersFailed(LLMError):
    pass


@dataclass(frozen=True)
class Target:
    provider: str
    model: str

    @classmethod
    def parse(cls, spec: str) -> Target:
        """``provider:model`` (the model may itself contain ``:``)."""
        provider, sep, model = spec.partition(":")
        if not sep or not model:
            raise ValueError(f"expected provider:model, got {spec!r}")
        return cls(provider, model)


class FallbackChain:
    def __init__(
        self,
        client: OpenAICompatClient,
        chain: Sequence[Target],
        retries: int = 3,
        max_wait_s: float = 90.0,
        backoff_s: float = 5.0,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if not chain:
            raise ValueError("empty fallback chain")
        self.client = client
        self.chain = list(chain)
        self.retries = retries
        self.max_wait_s = max_wait_s
        self.backoff_s = backoff_s
        self.sleep = sleep

    async def complete(self, messages: Sequence[Message]) -> Completion:
        errors: list[str] = []
        for t in self.chain:
            if not self.client.available(t.provider):
                errors.append(f"{t.provider}: no key")
                continue
            for attempt in range(self.retries + 1):
                try:
                    return await self.client.complete(t.provider, t.model, messages)
                except DailyCapReached as e:
                    errors.append(str(e))
                    break
                except RetryableError as e:
                    if e.retry_after_s is not None:
                        wait = e.retry_after_s
                    else:
                        wait = min(self.backoff_s * (2**attempt), self.max_wait_s)
                    if attempt == self.retries or wait > self.max_wait_s:
                        errors.append(str(e))
                        break
                    log.info("llm.retry", provider=t.provider, model=t.model, wait_s=wait)
                    await self.sleep(wait)
            log.warning("llm.fallback", provider=t.provider, model=t.model)
        raise AllProvidersFailed("; ".join(errors) or "no provider tried")
