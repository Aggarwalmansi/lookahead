"""Wall-time decomposition of one session (PRD 6.1).

``T_wall = T_llm + T_tool_stall + T_human + T_overhead`` on one timeline,
with disjoint components. Each session becomes a list of labelled intervals
and a sweep line gives every elementary segment to the highest-priority
active label:

    LLM  >  TOOL  >  HUMAN_PERMISSION  >  HUMAN_PROMPT  >  (overhead)

So a model request in flight always counts as LLM time; tool time is only
counted while no request is in flight ("stall"); parallel tools count once
(union, not sum); a permission wait counts only while nothing executes; the
rest is overhead.

Intervals (times are session-relative seconds):

* LLM: ``[t_request, t_end]`` of each step's LLM call.
* TOOL: ``[t_start, t_end]`` of each tool call (execution only), except the
  interactive tools in :data:`HUMAN_TOOLS`, whose "execution" is the user
  answering: those intervals are HUMAN_PROMPT.
* HUMAN_PERMISSION: ``[t_start - wait_human_s, t_start]`` when the hook
  merger separated a permission wait.
* HUMAN_PROMPT: from the end of the last activity (or the window start, or
  the previous prompt) to each ``user_prompt`` event; and the idle tail after
  a final ``end_turn`` up to the window end (the agent is done and waiting on
  the user).

The window is ``[min(0, earliest time), max(ended_at, latest time)]``: hook
``SessionStart`` / ``SessionEnd`` events can fall outside the span of the log
timestamps that define ``started_at`` / ``ended_at``.

Invariant: components sum to ``wall_s`` (within :data:`INVARIANT_TOL_S`). It
holds by construction of the sweep; ``tests/property`` checks the sweep
against an independent interval-union reference.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import IntEnum

from pydantic import JsonValue

from lookahead.ltf.schema import EventKind, Session, TimingQuality

INVARIANT_TOL_S = 1e-3

#: Tools that block on the user, not on computation (Claude Code names,
#: checked against the tool list of Claude Code 2.1 on 2026-11-29).
HUMAN_TOOLS: frozenset[str] = frozenset({"AskUserQuestion", "ExitPlanMode"})


class Kind(IntEnum):
    """Interval label; a larger value wins where intervals overlap."""

    HUMAN_PROMPT = 1
    HUMAN_PERMISSION = 2
    TOOL = 3
    LLM = 4


@dataclass(frozen=True, slots=True)
class Interval:
    start: float
    end: float
    kind: Kind


@dataclass(frozen=True, slots=True)
class Timeline:
    intervals: list[Interval]
    t0: float
    t1: float
    missing_llm: int
    missing_tool: int


@dataclass(frozen=True, slots=True)
class Decomposition:
    session_id: str
    timing_quality: TimingQuality
    wall_s: float
    llm_s: float
    tool_stall_s: float
    human_prompt_s: float
    human_permission_s: float
    overhead_s: float
    missing_llm: int
    missing_tool: int

    @property
    def human_s(self) -> float:
        return self.human_prompt_s + self.human_permission_s

    @property
    def overhead_frac(self) -> float:
        return self.overhead_s / self.wall_s if self.wall_s > 0 else 0.0

    def components_sum(self) -> float:
        return self.llm_s + self.tool_stall_s + self.human_s + self.overhead_s

    def to_json(self) -> dict[str, JsonValue]:
        d: dict[str, JsonValue] = asdict(self)
        d["timing_quality"] = self.timing_quality.value
        return d


def sweep(intervals: list[Interval], t0: float, t1: float) -> dict[Kind | None, float]:
    """Seconds of ``[t0, t1]`` owned by each kind (``None`` = overhead).

    O(n log n): sort the 2n endpoints, keep an active count per kind.
    """
    out: dict[Kind | None, float] = {k: 0.0 for k in Kind}
    out[None] = 0.0
    if t1 <= t0:
        return out
    points: list[tuple[float, int, Kind]] = []
    for iv in intervals:
        a, b = max(iv.start, t0), min(iv.end, t1)
        if b > a:
            points.append((a, 1, iv.kind))
            points.append((b, -1, iv.kind))
    points.sort(key=lambda p: p[0])
    active = dict.fromkeys(Kind, 0)
    prev = t0
    i = 0
    n = len(points)
    while i < n:
        t = points[i][0]
        if t > prev:
            out[_top(active)] += t - prev
            prev = t
        while i < n and points[i][0] == t:
            active[points[i][2]] += points[i][1]
            i += 1
    out[_top(active)] += t1 - prev
    return out


def _top(active: dict[Kind, int]) -> Kind | None:
    for k in (Kind.LLM, Kind.TOOL, Kind.HUMAN_PERMISSION, Kind.HUMAN_PROMPT):
        if active[k] > 0:
            return k
    return None


def session_intervals(session: Session) -> Timeline:
    """Labelled intervals and the time window of one session."""
    work: list[Interval] = []
    missing_llm = missing_tool = 0
    times: list[float] = [0.0]
    last_llm: tuple[float, str | None] | None = None
    for step in session.steps:
        lc = step.llm_call
        if lc is not None:
            if lc.t_request is not None and lc.t_end is not None:
                work.append(Interval(lc.t_request, lc.t_end, Kind.LLM))
            else:
                missing_llm += 1
            for t in (lc.t_request, lc.t_first_token, lc.t_end):
                if t is not None:
                    times.append(t)
            if lc.t_end is not None and (last_llm is None or lc.t_end >= last_llm[0]):
                last_llm = (lc.t_end, lc.stop_reason)
        for c in step.tool_calls:
            if c.t_start is not None and c.t_end is not None:
                kind = Kind.HUMAN_PROMPT if c.tool_raw in HUMAN_TOOLS else Kind.TOOL
                work.append(Interval(c.t_start, c.t_end, kind))
            else:
                missing_tool += 1
            if c.t_start is not None and c.wait_human_s > 0:
                work.append(Interval(c.t_start - c.wait_human_s, c.t_start, Kind.HUMAN_PERMISSION))
                times.append(c.t_start - c.wait_human_s)
            for t in (c.t_issue, c.t_start, c.t_end):
                if t is not None:
                    times.append(t)
    times.extend(e.t for e in session.events if e.t is not None)
    t0 = min(times)
    t1 = max(times)
    if session.started_at is not None and session.ended_at is not None:
        t1 = max(t1, (session.ended_at - session.started_at).total_seconds())

    human: list[Interval] = []
    ends = sorted(iv.end for iv in work)
    prompts = sorted(
        e.t for e in session.events if e.kind == EventKind.USER_PROMPT and e.t is not None
    )
    prev_prompt = t0
    j = 0
    last_end = t0
    for tp in prompts:
        while j < len(ends) and ends[j] <= tp:
            last_end = max(last_end, ends[j])
            j += 1
        start = max(last_end, prev_prompt)
        if tp > start:
            human.append(Interval(start, tp, Kind.HUMAN_PROMPT))
        prev_prompt = tp
    if last_llm is not None and last_llm[1] == "end_turn":
        tail_start = max([last_llm[0], *(iv.end for iv in work), *prompts])
        if t1 > tail_start:
            human.append(Interval(tail_start, t1, Kind.HUMAN_PROMPT))
    return Timeline(work + human, t0, t1, missing_llm, missing_tool)


def has_timing(session: Session) -> bool:
    if any(e.t is not None for e in session.events):
        return True
    for step in session.steps:
        lc = step.llm_call
        if lc is not None and (lc.t_request is not None or lc.t_end is not None):
            return True
        if any(c.t_start is not None or c.t_end is not None for c in step.tool_calls):
            return True
    return False


def decompose(session: Session) -> Decomposition | None:
    """Decomposition of ``session``, or ``None`` if it carries no timing."""
    if not has_timing(session):
        return None
    tl = session_intervals(session)
    got = sweep(tl.intervals, tl.t0, tl.t1)
    return Decomposition(
        session_id=session.session_id,
        timing_quality=session.timing_quality,
        wall_s=tl.t1 - tl.t0,
        llm_s=got[Kind.LLM],
        tool_stall_s=got[Kind.TOOL],
        human_prompt_s=got[Kind.HUMAN_PROMPT],
        human_permission_s=got[Kind.HUMAN_PERMISSION],
        overhead_s=got[None],
        missing_llm=tl.missing_llm,
        missing_tool=tl.missing_tool,
    )
