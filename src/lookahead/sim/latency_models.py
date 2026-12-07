"""Latency models for the simulator (PRD 12.2, ADR 0021).

The simulator needs a duration for every call that has no recorded one: a
speculative tool call with no matching later call, and every LLM step of a
dataset session without timing. This module fits those from sessions that
have timing:

* **Tools:** a log-normal per canonical tool (maximum likelihood, from
  :func:`lookahead.profile.tools.fit_lognormal`), plus one pooled over all
  tools. A tool with fewer than ``min_n`` samples draws from the pooled fit.
* **LLM steps:** the empirical distribution of ``t_end - t_request`` per
  model family (``claude-opus-5-5`` -> ``claude-opus``), plus a pooled one,
  resampled with replacement.

Exact-timing sessions are used when there are any; otherwise approximate
ones, and the models say so in ``timing_quality``. Approximate timing puts
permission waits inside tool time (PRD 5.1), so those tool fits are biased
long. Interactive tools (``HUMAN_TOOLS``) and calls that never ran
(denied, cancelled) are left out.

Every draw carries the models' ``version``, a content hash of the fitted
parameters, so each simulated result records which model produced it.
All randomness comes from the ``random.Random`` the caller passes in.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from lookahead.ltf.schema import Session, TimingQuality, ToolStatus
from lookahead.profile.decompose import HUMAN_TOOLS
from lookahead.profile.tools import LogNormalFit, duration, fit_lognormal

FORMAT = "lookahead.sim.latency/1"
#: Fewest samples for a per-tool or per-family model; below it the pooled one is used.
MIN_N = 5
#: Key of the model pooled over all tools, or over all model families.
POOLED = "*"

_EXECUTED = frozenset({ToolStatus.OK, ToolStatus.ERROR, ToolStatus.TIMEOUT})


def model_family(model: str | None) -> str:
    """The model name up to its first token with a digit.

    ``claude-opus-5-5`` -> ``claude-opus``, ``gpt-4o`` -> ``gpt``. A provider
    prefix (``openai/...``) is dropped. A name that starts with a digit token
    (``o3-mini``) is kept whole. ``None`` or empty -> ``unknown``.
    """
    if not model:
        return "unknown"
    name = model.lower().rsplit("/", 1)[-1]
    parts: list[str] = []
    for tok in name.split("-"):
        if any(ch.isdigit() for ch in tok):
            break
        parts.append(tok)
    return "-".join(parts) or name


@dataclass(frozen=True, slots=True)
class Draw:
    seconds: float
    #: ``tool:<canonical tool>``, ``tool:*``, ``llm:<family>`` or ``llm:*``.
    source: str
    version: str


@dataclass(frozen=True)
class LatencyModels:
    tools: Mapping[str, LogNormalFit]
    #: Sorted LLM step durations (s) per model family, and pooled under ``POOLED``.
    llm: Mapping[str, tuple[float, ...]]
    timing_quality: TimingQuality
    n_sessions: int
    min_n: int = MIN_N
    version: str = field(init=False)

    def __post_init__(self) -> None:
        blob = json.dumps(self._payload(), sort_keys=True, separators=(",", ":"))
        object.__setattr__(self, "version", "lm1-" + hashlib.sha256(blob.encode()).hexdigest()[:16])

    def _payload(self) -> dict[str, Any]:
        return {
            "format": FORMAT,
            "timing_quality": self.timing_quality.value,
            "n_sessions": self.n_sessions,
            "min_n": self.min_n,
            "tools": {
                t: {"mu": f.mu, "sigma": f.sigma, "ks_d": f.ks_d, "n": f.n}
                for t, f in sorted(self.tools.items())
            },
            "llm": {k: list(v) for k, v in sorted(self.llm.items())},
        }

    def tool_draw(self, tool: str, rng: random.Random) -> Draw:
        """Execution time of one call of canonical ``tool``."""
        key = tool
        fit = self.tools.get(tool)
        if fit is None or fit.n < self.min_n:
            key, fit = POOLED, self.tools.get(POOLED)
        if fit is None:
            raise LookupError("no tool latency data")
        return Draw(rng.lognormvariate(fit.mu, fit.sigma), f"tool:{key}", self.version)

    def llm_draw(self, model: str | None, rng: random.Random) -> Draw:
        """Duration of one LLM step of ``model`` (request to last token)."""
        key = model_family(model)
        xs = self.llm.get(key, ())
        if len(xs) < self.min_n:
            key, xs = POOLED, self.llm.get(POOLED, ())
        if not xs:
            raise LookupError("no LLM latency data")
        return Draw(rng.choice(xs), f"llm:{key}", self.version)

    def to_json(self) -> dict[str, Any]:
        return {**self._payload(), "version": self.version}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> LatencyModels:
        if d.get("format") != FORMAT:
            raise ValueError(f"not a latency model file: format {d.get('format')!r}")
        m = cls(
            tools={t: LogNormalFit(**f) for t, f in d["tools"].items()},
            llm={k: tuple(float(x) for x in v) for k, v in d["llm"].items()},
            timing_quality=TimingQuality(d["timing_quality"]),
            n_sessions=int(d["n_sessions"]),
            min_n=int(d["min_n"]),
        )
        if d.get("version") != m.version:
            raise ValueError(f"version {d.get('version')!r} does not match contents ({m.version})")
        return m


def fit_latency_models(sessions: Iterable[Session], min_n: int = MIN_N) -> LatencyModels:
    """Fit tool and LLM latency models; exact-timing sessions win if there are any."""
    timed = [s for s in sessions if s.timing_quality is not TimingQuality.NONE]
    exact = [s for s in timed if s.timing_quality is TimingQuality.EXACT]
    use = exact or timed
    if exact:
        quality = TimingQuality.EXACT
    else:
        quality = TimingQuality.APPROXIMATE if timed else TimingQuality.NONE
    tool_xs: dict[str, list[float]] = {}
    llm_xs: dict[str, list[float]] = {}
    for s in use:
        for step in s.steps:
            lc = step.llm_call
            if lc is not None and lc.t_request is not None and lc.t_end is not None:
                d = lc.t_end - lc.t_request
                if d > 0:
                    llm_xs.setdefault(model_family(lc.model or s.model), []).append(d)
            for c in step.tool_calls:
                if c.tool_raw in HUMAN_TOOLS or c.status not in _EXECUTED:
                    continue
                t = duration(c)
                if t is not None and t > 0:
                    tool_xs.setdefault(c.tool.value, []).append(t)
    tool_xs[POOLED] = [x for xs in tool_xs.values() for x in xs]
    llm_xs[POOLED] = [x for xs in llm_xs.values() for x in xs]
    tools = {t: f for t, xs in tool_xs.items() if (f := fit_lognormal(xs)) is not None}
    llm = {k: tuple(sorted(xs)) for k, xs in llm_xs.items() if xs}
    return LatencyModels(tools, llm, quality, len(use), min_n)
