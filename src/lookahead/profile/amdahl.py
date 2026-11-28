"""Hideable tool time and the Amdahl ceiling (PRD 6.2).

If a step's tool calls had been known when its LLM call started, their
execution could have overlapped that LLM call. Per step:

    hideable_step = min(tool_path_step, llm_step)

where ``tool_path_step`` is the critical path through the step's batches
(sum over batches of the longest call), so parallel calls are not summed.
For a single call this is the PRD's ``min(tool duration, preceding LLM
time)``. The session total is capped by the measured ``T_tool_stall``: time
that never stalled cannot be hidden. Interactive tools (``HUMAN_TOOLS``,
e.g. ``AskUserQuestion``) are never hideable. Then

    f = hideable / T_active,   S_max = 1 / ((1 - f) + f / s),   s -> inf: 1 / (1 - f)

with ``T_active = T_wall - T_human``: speculation can only shorten the time
the agent is working, and sessions left open for days would otherwise make
every ceiling 1.00x (see docs/CORRECTIONS.md 16).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from pydantic import JsonValue

from lookahead.ltf.schema import Session
from lookahead.profile.critical_path import batches, llm_duration, tool_duration
from lookahead.profile.decompose import HUMAN_TOOLS, Decomposition


@dataclass(frozen=True, slots=True)
class Ceiling:
    active_s: float
    hideable_s: float
    f: float
    s_max: float

    def to_json(self) -> dict[str, JsonValue]:
        d: dict[str, JsonValue] = asdict(self)
        return d


def amdahl(f: float, s: float = math.inf) -> float:
    """Overall speedup when a fraction ``f`` of the time gets ``s`` times faster."""
    if not 0.0 <= f <= 1.0:
        raise ValueError(f"f must be in [0, 1], got {f}")
    if s <= 0:
        raise ValueError(f"s must be positive, got {s}")
    rest = (1.0 - f) + (0.0 if math.isinf(s) else f / s)
    return math.inf if rest == 0 else 1.0 / rest


def step_hideable(session: Session) -> list[float]:
    out = []
    for step in session.steps:
        compute = [c for c in step.tool_calls if c.tool_raw not in HUMAN_TOOLS]
        path = sum(max(tool_duration(c) for c in b) for b in batches(compute))
        out.append(min(path, llm_duration(step.llm_call)))
    return out


def hideable_s(session: Session) -> float:
    """Uncapped hideable seconds of ``session``."""
    return sum(step_hideable(session))


def ceiling(session: Session, d: Decomposition) -> Ceiling:
    h = min(hideable_s(session), d.tool_stall_s)
    active = d.wall_s - d.human_s
    f = min(1.0, h / active) if active > 0 else 0.0
    return Ceiling(active_s=active, hideable_s=h, f=f, s_max=amdahl(f))


def combine(ceilings: Iterable[Ceiling]) -> Ceiling:
    """Time-weighted ceiling over many sessions."""
    cs = list(ceilings)
    active = sum(c.active_s for c in cs)
    hide = sum(c.hideable_s for c in cs)
    f = min(1.0, hide / active) if active > 0 else 0.0
    return Ceiling(active_s=active, hideable_s=hide, f=f, s_max=amdahl(f))
