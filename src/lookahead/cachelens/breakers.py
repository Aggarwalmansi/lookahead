"""Prefix-level cache-breaker classification (PRD 11.1, 11.4).

Input: consecutive prompts with full segments (reference agent, or a user's
own ``--keep-content`` traces). The first divergent segment between two
consecutive prompts of a conversation decides the cause:

1. ``volatile_system``: the system segment differs only in a volatile value
   (timestamp, UUID, random id, long number or high-entropy token).
2. ``tools_changed``: the tool definitions changed or were reordered.
3. ``history_rewritten``: an earlier turn changed (compaction,
   summarisation, edited message).
4. ``ttl_expiry``: no divergence, but the gap exceeds the cache TTL.
5. ``model_switch``: the model changed (caches are per model).

``system_edited`` covers a system prompt changed in ordinary words (a real
edit, not a volatile value). A pure append within the TTL is not a break.
Each finding carries the tokens that had to be written again and the money
that cost relative to a cache read, and a one-line fix.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from lookahead.cachelens.pricing import DEFAULT_TTL, ModelPrice
from lookahead.cachelens.radix import Segment, approx_tokens
from lookahead.ltf.schema import SegmentKind


class Breaker(StrEnum):
    VOLATILE_SYSTEM = "volatile_system"
    TOOLS_CHANGED = "tools_changed"
    HISTORY_REWRITTEN = "history_rewritten"
    TTL_EXPIRY = "ttl_expiry"
    MODEL_SWITCH = "model_switch"
    SYSTEM_EDITED = "system_edited"


FIXES: dict[Breaker, str] = {
    Breaker.VOLATILE_SYSTEM: "Move the changing value (date, id) out of the system prompt "
    "into the latest user message, or round it (date instead of time).",
    Breaker.TOOLS_CHANGED: "Keep the tool list fixed and sorted for the whole session; "
    "enable or disable tools without reordering them.",
    Breaker.HISTORY_REWRITTEN: "Compact less often and only at the end of history; never "
    "edit earlier turns in place.",
    Breaker.TTL_EXPIRY: "Use the 1-hour cache TTL for long pauses, or send a small "
    "keep-warm request before the TTL ends.",
    Breaker.MODEL_SWITCH: "Keep one model per conversation; route side tasks to a separate "
    "conversation instead of switching mid-session.",
    Breaker.SYSTEM_EDITED: "Freeze the system prompt for the session; append new "
    "instructions as messages instead.",
}


@dataclass(frozen=True, slots=True)
class PromptRecord:
    t: float
    model: str
    segments: tuple[Segment, ...]


@dataclass(frozen=True, slots=True)
class Finding:
    index: int  # index of the prompt whose cache broke
    kind: Breaker
    segment_index: int | None
    tokens_lost: int
    usd_lost: float | None
    fix: str


_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_NUMERIC_ISH = re.compile(r"[0-9a-fA-F:\-T.Z+/_ ]*[0-9][0-9a-fA-F:\-T.Z+/_ ]*")


def _entropy(s: str) -> float:
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values()) if n else 0.0


def is_volatile_change(old: str, new: str) -> bool:
    """Does ``new`` differ from ``old`` only by volatile values?"""
    a, b = approx_tokens(old), approx_tokens(new)
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    j = 0
    while j < min(len(a), len(b)) - i and a[-1 - j] == b[-1 - j]:
        j += 1
    changed = ["".join(a[i : len(a) - j]).strip(), "".join(b[i : len(b) - j]).strip()]
    if not any(changed):
        return False
    for s in changed:
        if not s:
            continue
        if _UUID.search(s) or _NUMERIC_ISH.fullmatch(s):
            continue
        if len(s) >= 8 and " " not in s and _entropy(s) >= 3.0:
            continue
        return False
    return True


def tokens_of(segments: Sequence[Segment]) -> int:
    return sum(len(approx_tokens(s.text)) for s in segments)


def classify(
    prev: PromptRecord,
    cur: PromptRecord,
    index: int,
    ttl_s: float = 300.0,
    price: ModelPrice | None = None,
) -> Finding | None:
    """Why ``cur`` could not reuse ``prev``'s cached prefix, or ``None``."""
    seg: int | None = None
    if prev.model != cur.model:
        kind = Breaker.MODEL_SWITCH
        lost = tokens_of(prev.segments)
    else:
        n = min(len(prev.segments), len(cur.segments))
        seg = next((i for i in range(n) if prev.segments[i] != cur.segments[i]), None)
        if seg is None and len(cur.segments) < len(prev.segments):
            seg = n  # history truncated
        if seg is None:
            if cur.t - prev.t <= ttl_s:
                return None
            kind = Breaker.TTL_EXPIRY
            lost = tokens_of(prev.segments)
        else:
            old = prev.segments[seg] if seg < len(prev.segments) else None
            lost = tokens_of(prev.segments[seg:])
            if old is None:
                kind = Breaker.HISTORY_REWRITTEN
            elif old.kind == SegmentKind.SYSTEM:
                new = cur.segments[seg] if seg < len(cur.segments) else Segment(old.kind, "")
                volatile = new.kind == old.kind and is_volatile_change(old.text, new.text)
                kind = Breaker.VOLATILE_SYSTEM if volatile else Breaker.SYSTEM_EDITED
            elif old.kind == SegmentKind.TOOLS:
                kind = Breaker.TOOLS_CHANGED
            else:
                kind = Breaker.HISTORY_REWRITTEN
    usd = None
    if price is not None:
        p = price.prices(lost)
        usd = lost * (p.write_price(DEFAULT_TTL) - p.read_price()) / 1e6
    return Finding(index, kind, seg, lost, usd, FIXES[kind])


def audit_prompts(
    prompts: Sequence[PromptRecord], ttl_s: float = 300.0, price: ModelPrice | None = None
) -> list[Finding]:
    out = []
    for i in range(1, len(prompts)):
        f = classify(prompts[i - 1], prompts[i], i, ttl_s, price)
        if f is not None:
            out.append(f)
    return out
