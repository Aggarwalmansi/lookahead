"""Prompt blocks and a radix tree of block hashes (PRD 11.2).

Prompts are tokenised approximately, cut into fixed blocks of
:data:`BLOCK_TOKENS` tokens and each block is hashed chained with its
predecessor, like paged KV blocks in an inference server: two prompts share
block *i* only if they share every token up to the end of block *i*.

Tokenisation is an **estimate**: a regex split into words, single
punctuation characters and whitespace runs. ``tiktoken`` is not used because
it downloads its vocabulary over the network on first use (CORRECTIONS 22);
provider tokenizers differ anyway, so every token count here is labelled an
estimate.

The tree stores one node per block on a path from the root. A node can be a
cache *entry* (a prefix the provider stored) with an expiry time. The
longest cached prefix of a new prompt is the deepest live entry on its path:
O(prompt blocks) per lookup.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from lookahead.ltf.schema import SegmentKind

BLOCK_TOKENS = 64
_TOKEN_RE = re.compile(r"\w+|[^\w\s]|\s+")


def approx_tokens(text: str) -> list[str]:
    """Approximate tokens (estimate; not any provider's tokenizer)."""
    return _TOKEN_RE.findall(text)


@dataclass(frozen=True, slots=True)
class Segment:
    """One prompt segment with its text (in memory only, never stored)."""

    kind: SegmentKind
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(f"{self.kind.value}\0{self.text}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PromptBlocks:
    """A prompt as chained block hashes."""

    hashes: tuple[str, ...]
    block_tokens: tuple[int, ...]
    segment_end_blocks: tuple[int, ...]  # block count at each segment end
    n_tokens: int

    def tokens_upto(self, n_blocks: int) -> int:
        return sum(self.block_tokens[:n_blocks])


def blockify(segments: Sequence[Segment], block: int = BLOCK_TOKENS) -> PromptBlocks:
    """Chained block hashes. A segment boundary always closes a block, so
    breakpoints at segment ends fall on block boundaries."""
    hashes: list[str] = []
    sizes: list[int] = []
    ends: list[int] = []
    prev = b""
    total = 0
    for seg in segments:
        toks = approx_tokens(seg.text)
        total += len(toks)
        chunks = [toks[i : i + block] for i in range(0, len(toks), block)] or [[]]
        for i, chunk in enumerate(chunks):
            h = hashlib.sha256()
            h.update(prev)
            h.update(seg.kind.value.encode())
            h.update(str(i).encode())
            h.update("\0".join(chunk).encode())
            prev = h.digest()
            hashes.append(prev.hex())
            sizes.append(len(chunk))
        ends.append(len(hashes))
    return PromptBlocks(tuple(hashes), tuple(sizes), tuple(ends), total)


@dataclass(slots=True)
class _Node:
    children: dict[str, _Node] = field(default_factory=dict)
    expires: float | None = None  # set when this prefix is a cache entry


class RadixTree:
    """Trie of chained block hashes with per-entry expiry."""

    def __init__(self) -> None:
        self._root = _Node()

    def insert(self, p: PromptBlocks, n_blocks: int, now: float, ttl_s: float) -> None:
        """Store the first ``n_blocks`` blocks of ``p`` as an entry until ``now + ttl_s``."""
        if n_blocks <= 0:
            return
        node = self._root
        for h in p.hashes[:n_blocks]:
            node = node.children.setdefault(h, _Node())
        node.expires = max(node.expires or 0.0, now + ttl_s)

    def longest(self, p: PromptBlocks, now: float) -> int:
        """Blocks in the deepest live entry on ``p``'s path (0 if none)."""
        node = self._root
        best = 0
        for i, h in enumerate(p.hashes, 1):
            nxt = node.children.get(h)
            if nxt is None:
                break
            node = nxt
            if node.expires is not None and node.expires > now:
                best = i
        return best

    def refresh(self, p: PromptBlocks, n_blocks: int, now: float, ttl_s: float) -> None:
        """A hit restarts the entry's lifetime (Anthropic: reads refresh)."""
        self.insert(p, n_blocks, now, ttl_s)

    def __len__(self) -> int:
        n = 0
        stack = [self._root]
        while stack:
            node = stack.pop()
            n += node.expires is not None
            stack.extend(node.children.values())
        return n
