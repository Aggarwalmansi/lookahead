"""Provider prompt-cache policies (PRD 11.3).

Each policy has ``lookup(prompt, now) -> cached_tokens`` and
``insert(prompt, now)``. Rules come from the providers' docs, read
2026-11-29 (ADR 0015):

* **Anthropic**: explicit breakpoints (at most 4); an entry is the prefix up
  to a breakpoint; default TTL 5 minutes (1 hour optional); a hit refreshes
  the TTL; prompts below a per-model minimum are not cached.
* **OpenAI**: automatic prefix caching above 1,024 tokens; GPT-5.6+ keep
  entries at least 30 minutes by default; older models report cached tokens
  rounded down to a multiple of 128.
* **Gemini**: implicit (automatic) caching; Gemini 4 minimum 4,096 tokens.
  The docs state no TTL for implicit caching, so ``ttl_s`` is a required
  argument and any value is an assumption the caller must label.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from lookahead.cachelens.radix import PromptBlocks, RadixTree


class CachePolicy(Protocol):
    name: str

    def lookup(self, prompt: PromptBlocks, now: float) -> int: ...

    def insert(self, prompt: PromptBlocks, now: float) -> None: ...


class AnthropicPolicy:
    """Explicit breakpoints at the end of the given segments (by index; -1 =
    last segment), at most 4."""

    name = "anthropic"
    MAX_BREAKPOINTS = 4

    def __init__(
        self,
        breakpoint_segments: Sequence[int] = (-1,),
        ttl_s: float = 300.0,
        min_tokens: int = 1024,
    ) -> None:
        if not 1 <= len(breakpoint_segments) <= self.MAX_BREAKPOINTS:
            raise ValueError("Anthropic allows 1 to 4 cache breakpoints")
        self.breakpoint_segments = tuple(breakpoint_segments)
        self.ttl_s = ttl_s
        self.min_tokens = min_tokens
        self.tree = RadixTree()

    def _breakpoints(self, p: PromptBlocks) -> list[int]:
        ends = p.segment_end_blocks
        out = set()
        for i in self.breakpoint_segments:
            if -len(ends) <= i < len(ends):
                out.add(ends[i])
        return sorted(b for b in out if p.tokens_upto(b) >= self.min_tokens)

    def lookup(self, prompt: PromptBlocks, now: float) -> int:
        n = self.tree.longest(prompt, now)
        if n:
            self.tree.refresh(prompt, n, now, self.ttl_s)
        return prompt.tokens_upto(n)

    def insert(self, prompt: PromptBlocks, now: float) -> None:
        for b in self._breakpoints(prompt):
            self.tree.insert(prompt, b, now, self.ttl_s)


class AutomaticPolicy:
    """Automatic prefix caching (OpenAI, Gemini implicit): every block
    boundary of a sent prompt becomes an entry."""

    def __init__(
        self, name: str, ttl_s: float, min_tokens: int, granularity: int | None = None
    ) -> None:
        self.name = name
        self.ttl_s = ttl_s
        self.min_tokens = min_tokens
        self.granularity = granularity
        self.tree = RadixTree()

    def lookup(self, prompt: PromptBlocks, now: float) -> int:
        n = self.tree.longest(prompt, now)
        tokens = prompt.tokens_upto(n)
        if tokens < self.min_tokens:
            return 0
        if self.granularity:
            tokens -= tokens % self.granularity
        return tokens

    def insert(self, prompt: PromptBlocks, now: float) -> None:
        if prompt.n_tokens < self.min_tokens:
            return
        for b in range(1, len(prompt.hashes) + 1):
            self.tree.insert(prompt, b, now, self.ttl_s)


def openai_policy(ttl_s: float = 1800.0, legacy: bool = False) -> AutomaticPolicy:
    """GPT-5.6+: 30-minute minimum lifetime, exact boundaries. ``legacy``:
    GPT-5.5 and earlier, cached tokens reported in multiples of 128 and an
    in-memory lifetime of roughly 5-10 idle minutes (``ttl_s`` is then an
    assumption)."""
    return AutomaticPolicy("openai", ttl_s, 1024, 128 if legacy else None)


def gemini_policy(ttl_s: float, min_tokens: int = 4096) -> AutomaticPolicy:
    return AutomaticPolicy("gemini", ttl_s, min_tokens)
