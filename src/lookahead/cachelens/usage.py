"""Usage-level cache audit (PRD 11.1): works on provider usage numbers only.

For consecutive LLM calls *a*, *b* of one session (a conversation), *b*'s
prompt starts with *a*'s whole prompt, so the expected cached prefix is
``a.input + a.cache_read + a.cache_write``. A **break** is
``b.cache_read < BREAK_RATIO * expected`` (with ``expected`` at least the
model's minimum cacheable length). The cause is read from context:

* ``model_switch``: *b* uses another model (caches are per model);
* ``history_rewritten``: a compaction event lies between *a* and *b*;
* ``ttl_expiry``: the gap from *a*'s end to *b*'s request exceeds the TTL in
  force (1 hour once the session wrote any 1-hour cache entry, else 5 min);
* ``unknown``: anything else (system or tool-list changes are not visible
  in usage numbers; prefix-level analysis is needed for those).

Money lost per break: the missing tokens priced as a cache write instead of
a cache read, at the model's prices in ``pricing.yaml``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from lookahead.cachelens.pricing import DEFAULT_TTL, LONG_TTL, Pricing, prompt_tokens
from lookahead.ltf.schema import EventKind, LLMCall, Session

BREAK_RATIO = 0.5
TTL_5M_S = 300.0
TTL_1H_S = 3600.0
DEFAULT_MIN_TOKENS = 1024


@dataclass(frozen=True, slots=True)
class UsageBreak:
    session_id: str
    step_idx: int
    kind: str
    expected_tokens: int
    cache_read_tokens: int
    missing_tokens: int
    gap_s: float | None
    usd_lost: float | None


@dataclass(slots=True)
class CacheAudit:
    calls: int = 0
    prompt_tokens: int = 0
    cache_read_tokens: int = 0
    breaks: list[UsageBreak] = field(default_factory=list)

    @property
    def hit_rate(self) -> float | None:
        return self.cache_read_tokens / self.prompt_tokens if self.prompt_tokens else None

    def by_kind(self) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for b in self.breaks:
            d = out.setdefault(b.kind, {"breaks": 0, "missing_tokens": 0, "usd_lost": 0.0})
            d["breaks"] += 1
            d["missing_tokens"] += b.missing_tokens
            d["usd_lost"] += b.usd_lost or 0.0
        return dict(sorted(out.items(), key=lambda kv: -kv[1]["missing_tokens"]))

    def merge(self, other: CacheAudit) -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.breaks.extend(other.breaks)


def _calls(session: Session) -> list[LLMCall]:
    return [
        s.llm_call
        for s in session.steps
        if s.llm_call is not None and s.llm_call.input_tokens is not None
    ]


def audit_session(session: Session, pricing: Pricing | None = None) -> CacheAudit:
    audit = CacheAudit()
    compactions = sorted(
        e.t for e in session.events if e.kind == EventKind.COMPACTION and e.t is not None
    )
    long_ttl = False
    prev: LLMCall | None = None
    for lc in _calls(session):
        audit.calls += 1
        audit.prompt_tokens += prompt_tokens(lc)
        audit.cache_read_tokens += lc.cache_read_tokens or 0
        if prev is not None:
            mp = pricing.lookup(lc.model) if pricing else None
            min_tokens = (mp.min_cacheable_tokens if mp else None) or DEFAULT_MIN_TOKENS
            expected = prompt_tokens(prev)
            read = lc.cache_read_tokens or 0
            if expected >= min_tokens and read < BREAK_RATIO * expected:
                gap = (
                    lc.t_request - prev.t_end
                    if lc.t_request is not None and prev.t_end is not None
                    else None
                )
                ttl = TTL_1H_S if long_ttl else TTL_5M_S
                lo = prev.t_end if prev.t_end is not None else prev.t_request
                hi = lc.t_request if lc.t_request is not None else lc.t_end
                if prev.model and lc.model and prev.model != lc.model:
                    kind = "model_switch"
                elif lo is not None and hi is not None and any(lo <= t <= hi for t in compactions):
                    kind = "history_rewritten"
                elif gap is not None and gap > ttl:
                    kind = "ttl_expiry"
                else:
                    kind = "unknown"
                missing = expected - read
                usd = None
                if mp is not None:
                    p = mp.prices(prompt_tokens(lc))
                    w = p.write_price(LONG_TTL if long_ttl else DEFAULT_TTL)
                    usd = missing * (w - p.read_price()) / 1e6
                audit.breaks.append(
                    UsageBreak(
                        session.session_id, lc.step_idx, kind, expected, read, missing, gap, usd
                    )
                )
        long_ttl = long_ttl or bool(lc.cache_write_1h_tokens)
        prev = lc
    return audit


def audit_sessions(sessions: Iterable[Session], pricing: Pricing | None = None) -> CacheAudit:
    total = CacheAudit()
    for s in sessions:
        total.merge(audit_session(s, pricing))
    return total


def kinds(audit: CacheAudit) -> Counter[str]:
    return Counter(b.kind for b in audit.breaks)
