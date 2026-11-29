"""Expected-value gate (PRD 9.3, ADR 0006).

    EV(c) = p * v_t * min(L(c), T_lead) - risk * (1 - p) * C_waste(c) - C_contend(c)

* ``v_t``: value of the user's time, INR per second (config; default
  1,000 INR/hour).
* ``L(c)``: predicted latency of ``c``: an EWMA of past durations per
  ``(tool, args class)``; for E1 the larger of the EWMA and the p90 of the
  last 50 runs, since test runs are heavy-tailed.
* ``T_lead``: predicted time until the agent's next call, the median of
  the last 20 model-step gaps. Until one gap is observed it is 0, so
  nothing is speculated on a cold start: this is the term that makes the
  gate respect Amdahl.
* ``C_waste``: expected CPU-seconds x local CPU price, plus any paid API
  cost of the tool, plus rate-limit pressure (the fraction of the
  upstream's speculative budget one call uses x a penalty).
* ``C_contend``: a flat penalty when the CPU is above 70% busy or the
  upstream's concurrency is at its limit.

Admit iff ``EV > 0``.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass, field

from lookahead.ltf.schema import Effect


@dataclass(frozen=True)
class Costs:
    value_of_time_inr_per_hour: float = 1000.0
    #: INR per CPU-second. Default: a 15 W core for 1 s is ~4.2e-6 kWh; at
    #: ~10 INR/kWh that is ~4e-5 INR; rounded up to 1e-4 to stay cautious.
    cpu_price_inr_per_s: float = 1e-4
    risk_aversion: float = 1.0
    rate_limit_penalty_inr: float = 0.05
    contention_penalty_inr: float = 1.0
    cpu_busy_threshold: float = 0.70
    #: Latency prior (s) before a tool has been observed, by class.
    prior_latency_s: dict[Effect, float] = field(
        default_factory=lambda: {Effect.LOCAL_READ: 0.05, Effect.HERMETIC_COMPUTE: 5.0}
    )
    default_prior_latency_s: float = 0.5

    @property
    def v_t(self) -> float:
        return self.value_of_time_inr_per_hour / 3600.0


class LatencyModel:
    """Per-key EWMA of durations, plus p90 of the last ``window`` for E1."""

    def __init__(self, alpha: float = 0.3, window: int = 50) -> None:
        self.alpha = alpha
        self.window = window
        self._ewma: dict[str, float] = {}
        self._recent: dict[str, deque[float]] = {}

    def observe(self, key: str, seconds: float) -> None:
        s = max(0.0, seconds)
        prev = self._ewma.get(key)
        self._ewma[key] = s if prev is None else (1 - self.alpha) * prev + self.alpha * s
        self._recent.setdefault(key, deque(maxlen=self.window)).append(s)

    def predict(self, key: str, effect: Effect, costs: Costs) -> float:
        e = self._ewma.get(key)
        if e is None:
            return costs.prior_latency_s.get(effect, costs.default_prior_latency_s)
        if effect is Effect.HERMETIC_COMPUTE:
            r = sorted(self._recent[key])
            p90 = r[min(len(r) - 1, int(0.9 * len(r)))]
            return max(e, p90)
        return e


class LeadModel:
    """Median of the last ``window`` gaps between a result and the next call."""

    def __init__(self, window: int = 20) -> None:
        self._gaps: deque[float] = deque(maxlen=window)

    def observe(self, gap_s: float) -> None:
        if gap_s >= 0:
            self._gaps.append(gap_s)

    def predict(self) -> float:
        return statistics.median(self._gaps) if self._gaps else 0.0


@dataclass(frozen=True)
class Candidate:
    """A concrete call the engine could speculate, with the gate's inputs."""

    key: str  # args_key
    latency_key: str  # (tool, args class)
    effect: Effect
    p: float
    cpu_s: float = 0.0  # expected CPU-seconds if run
    api_cost_inr: float = 0.0
    upstream: str = "local"
    rate_fraction: float = 0.0  # fraction of the upstream's speculative budget one call uses


@dataclass(frozen=True)
class Context:
    t_lead_s: float
    cpu_busy: float = 0.0
    upstream_full: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Value:
    ev: float
    gain: float
    waste: float
    contend: float
    latency_s: float


def expected_value(c: Candidate, latency_s: float, ctx: Context, costs: Costs) -> Value:
    hide = min(latency_s, ctx.t_lead_s)
    gain = c.p * costs.v_t * hide
    waste_cost = (
        c.cpu_s * costs.cpu_price_inr_per_s
        + c.api_cost_inr
        + c.rate_fraction * costs.rate_limit_penalty_inr
    )
    waste = costs.risk_aversion * (1.0 - c.p) * waste_cost
    contend = (
        costs.contention_penalty_inr
        if ctx.cpu_busy > costs.cpu_busy_threshold or c.upstream in ctx.upstream_full
        else 0.0
    )
    return Value(gain - waste - contend, gain, waste, contend, latency_s)


def admit(v: Value) -> bool:
    return v.ev > 0.0
