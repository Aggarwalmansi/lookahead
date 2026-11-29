"""Effect lattice (PRD Section 7.1, ADR 0003).

The classes are those of :class:`lookahead.ltf.schema.Effect`. The policy
order is ``E0 < E1 < E2 < E3 < E4 < E5 = UNKNOWN``. Combining two sources of
evidence about one call is always the :func:`join` (the stricter class), so
a new source of evidence can only move a call up. The one exception, a user
override, lives in :mod:`lookahead.effects.classify` and is reported by
``lookahead doctor``.

This module is the lattice exactly as the PRD defines it. Changing it needs
the owner's approval (CLAUDE.md hard rule 7).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from lookahead.ltf.schema import Effect

__all__ = [
    "ORDER",
    "RULES",
    "SPECULABLE",
    "Effect",
    "Requirement",
    "Rule",
    "join",
    "leq",
    "parse_effect",
    "rank",
    "speculable",
]

#: Policy rank of each class. ``UNKNOWN`` ranks with ``E5``.
ORDER: dict[Effect, int] = {
    Effect.LOCAL_READ: 0,
    Effect.HERMETIC_COMPUTE: 1,
    Effect.NET_READ_TRUSTED: 2,
    Effect.NET_READ_UNTRUSTED: 3,
    Effect.LOCAL_WRITE: 4,
    Effect.EXTERNAL_EFFECT: 5,
    Effect.UNKNOWN: 5,
}


class Requirement(StrEnum):
    """What the engine must check before it may serve a speculative result."""

    READ_SET = "read_set_unchanged"  # E0: every stamped path unchanged at commit
    SANDBOX = "sandbox_and_merkle_root"  # E1: run in a sandbox copy; repo root unchanged
    UNTAINTED_ALLOWLISTED = "untainted_args_and_allowlisted_host"  # E2
    NEVER = "never"  # E3, E4, E5, UNKNOWN


@dataclass(frozen=True, slots=True)
class Rule:
    effect: Effect
    meaning: str
    requirement: Requirement
    fence: bool = False  # an E4 call invalidates intersecting speculative results


#: The speculation rule of each class, verbatim from PRD 7.1.
RULES: dict[Effect, Rule] = {
    Effect.LOCAL_READ: Rule(
        Effect.LOCAL_READ, "reads local state, writes nothing", Requirement.READ_SET
    ),
    Effect.HERMETIC_COMPUTE: Rule(
        Effect.HERMETIC_COMPUTE,
        "runs code that may write only scratch outputs",
        Requirement.SANDBOX,
    ),
    Effect.NET_READ_TRUSTED: Rule(
        Effect.NET_READ_TRUSTED,
        "idempotent read from an allowlisted host",
        Requirement.UNTAINTED_ALLOWLISTED,
    ),
    Effect.NET_READ_UNTRUSTED: Rule(
        Effect.NET_READ_UNTRUSTED, "read from arbitrary network destinations", Requirement.NEVER
    ),
    Effect.LOCAL_WRITE: Rule(
        Effect.LOCAL_WRITE, "changes local state", Requirement.NEVER, fence=True
    ),
    Effect.EXTERNAL_EFFECT: Rule(
        Effect.EXTERNAL_EFFECT, "changes the outside world", Requirement.NEVER
    ),
    Effect.UNKNOWN: Rule(Effect.UNKNOWN, "not classified; treated as E5", Requirement.NEVER),
}

#: Classes that may ever be speculated (subject to their requirement).
SPECULABLE: frozenset[Effect] = frozenset(
    e for e, r in RULES.items() if r.requirement is not Requirement.NEVER
)

_SHORT: dict[str, Effect] = {e.value.split("_", 1)[0]: e for e in Effect if e is not Effect.UNKNOWN}


def rank(effect: Effect) -> int:
    return ORDER[effect]


def leq(a: Effect, b: Effect) -> bool:
    """``a`` is at most as restrictive as ``b``."""
    return ORDER[a] <= ORDER[b]


def join(*effects: Effect) -> Effect:
    """Least upper bound: the strictest class. ``join()`` of nothing is ``E0``.

    At the top rank ``UNKNOWN`` wins over ``E5``, so "nobody knows" is not
    reported as a confident classification.
    """
    out = Effect.LOCAL_READ
    for e in effects:
        if ORDER[e] > ORDER[out] or (ORDER[e] == ORDER[out] and e is Effect.UNKNOWN):
            out = e
    return out


def speculable(effect: Effect) -> bool:
    return effect in SPECULABLE


def parse_effect(text: str) -> Effect:
    """Parse ``E0``..``E5``, ``UNKNOWN`` or a full serialised label."""
    t = text.strip()
    if t.upper() == "UNKNOWN":
        return Effect.UNKNOWN
    if t.upper() in _SHORT:
        return _SHORT[t.upper()]
    try:
        return Effect(t)
    except ValueError:
        pass
    try:
        return Effect[t.upper()]
    except KeyError:
        raise ValueError(f"unknown effect class: {text!r}") from None
