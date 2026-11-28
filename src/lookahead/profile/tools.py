"""Per-tool latency and output profiles (PRD 6.3).

For each canonical tool: count, timed count, p50 / p90 / p99 execution time,
total time, output size, error / denied / cancelled counts, and a log-normal
fit (maximum likelihood: mean and population s.d. of ``ln x``) with its
Kolmogorov-Smirnov statistic ``D``. The fit's parameters are estimated from
the same sample, so a textbook KS p-value would be optimistic (Lilliefors);
only ``D`` is reported. These fits feed the simulator (day 11).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass

from pydantic import JsonValue

from lookahead.ltf.schema import Session, ToolCall, ToolStatus


def duration(c: ToolCall) -> float | None:
    """Execution time (``t_end - t_start``), or ``None`` if unknown."""
    if c.t_start is None or c.t_end is None:
        return None
    return c.t_end - c.t_start


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile of an already sorted sequence."""
    if not xs:
        raise ValueError("quantile of empty sequence")
    pos = q * (len(xs) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def lognormal_cdf(x: float, mu: float, sigma: float) -> float:
    if x <= 0:
        return 0.0
    return 0.5 * (1.0 + math.erf((math.log(x) - mu) / (sigma * math.sqrt(2.0))))


def ks_statistic(sorted_xs: Sequence[float], cdf: Callable[[float], float]) -> float:
    """One-sample KS ``D = sup |F_n(x) - F(x)|`` for a sorted sample."""
    n = len(sorted_xs)
    d = 0.0
    for i, x in enumerate(sorted_xs):
        f = cdf(x)
        d = max(d, (i + 1) / n - f, f - i / n)
    return d


@dataclass(frozen=True, slots=True)
class LogNormalFit:
    mu: float
    sigma: float
    ks_d: float
    n: int


def fit_lognormal(xs: Iterable[float]) -> LogNormalFit | None:
    """MLE log-normal fit of the positive values; ``None`` if degenerate."""
    pos = sorted(x for x in xs if x > 0)
    n = len(pos)
    if n < 2:
        return None
    logs = [math.log(x) for x in pos]
    mu = sum(logs) / n
    var = sum((v - mu) ** 2 for v in logs) / n
    if var <= 0:
        return None
    sigma = math.sqrt(var)
    d = ks_statistic(pos, lambda x: lognormal_cdf(x, mu, sigma))
    return LogNormalFit(mu=mu, sigma=sigma, ks_d=d, n=n)


@dataclass(frozen=True, slots=True)
class ToolProfile:
    tool: str
    count: int
    timed: int
    p50_s: float | None
    p90_s: float | None
    p99_s: float | None
    total_s: float
    output_bytes_p50: float | None
    output_bytes_mean: float | None
    errors: int
    denied: int
    cancelled: int
    error_rate: float
    fit: LogNormalFit | None

    def to_json(self) -> dict[str, JsonValue]:
        d: dict[str, JsonValue] = asdict(self)
        return d


_ERROR = {ToolStatus.ERROR, ToolStatus.TIMEOUT}


def profile_calls(tool: str, calls: Sequence[ToolCall]) -> ToolProfile:
    durs = sorted(d for c in calls if (d := duration(c)) is not None)
    sizes = sorted(float(c.output_bytes) for c in calls if c.output_bytes is not None)
    errors = sum(c.status in _ERROR for c in calls)
    return ToolProfile(
        tool=tool,
        count=len(calls),
        timed=len(durs),
        p50_s=quantile(durs, 0.5) if durs else None,
        p90_s=quantile(durs, 0.9) if durs else None,
        p99_s=quantile(durs, 0.99) if durs else None,
        total_s=sum(durs),
        output_bytes_p50=quantile(sizes, 0.5) if sizes else None,
        output_bytes_mean=sum(sizes) / len(sizes) if sizes else None,
        errors=errors,
        denied=sum(c.status == ToolStatus.DENIED for c in calls),
        cancelled=sum(c.status == ToolStatus.CANCELLED for c in calls),
        error_rate=errors / len(calls) if calls else 0.0,
        fit=fit_lognormal(durs),
    )


def tool_profiles(sessions: Iterable[Session]) -> list[ToolProfile]:
    """Profiles per canonical tool, largest total time first."""
    by: dict[str, list[ToolCall]] = {}
    for s in sessions:
        for c in s.tool_calls():
            by.setdefault(c.tool.value, []).append(c)
    profs = [profile_calls(t, cs) for t, cs in by.items()]
    return sorted(profs, key=lambda p: (-p.total_s, -p.count, p.tool))
