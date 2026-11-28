"""The opportunity report (PRD 6.4): one JSON-serialisable model that the
terminal panel, the HTML report and ``--share`` text are all rendered from.

Totals of time use top-level sessions only: a subagent's time is already
inside its parent's ``subagent`` tool call (PRD 5.1). Tokens include
subagents, whose LLM calls are not counted in the parent. Sessions with
``timing_quality = none`` are counted but not decomposed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from lookahead import __version__
from lookahead.cachelens.pricing import Pricing, call_cost
from lookahead.cachelens.usage import audit_sessions
from lookahead.clock import Clock, MonotonicClock
from lookahead.ltf.schema import CanonicalTool, Session, TimingQuality
from lookahead.profile.amdahl import Ceiling, ceiling, combine
from lookahead.profile.critical_path import critical_path, llm_duration
from lookahead.profile.decompose import Decomposition, decompose
from lookahead.profile.repeats import READ_TOOLS, repeat_reads, runs_after_edits
from lookahead.profile.tools import LogNormalFit, ToolProfile, duration, quantile, tool_profiles

OVERHEAD_WARN_FRAC = 0.05
TOP_OPPORTUNITIES = 5

#: Tools whose calls are candidates for "pre-run while the model thinks".
SPECULABLE: frozenset[CanonicalTool] = READ_TOOLS | {
    CanonicalTool.RUN_SHELL_READ,
    CanonicalTool.RUN_BUILD,
    CanonicalTool.RUN_LINT,
    CanonicalTool.WEB_FETCH,
    CanonicalTool.WEB_SEARCH,
    CanonicalTool.MCP_READ,
}


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Inputs(_M):
    source: str
    sessions: int
    subagent_sessions: int
    untimed_sessions: int
    by_timing: dict[str, int]
    by_source: dict[str, int]


class Tokens(_M):
    input: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0
    llm_calls_with_usage: int = 0


class CeilingM(_M):
    active_s: float
    hideable_s: float
    f: float
    s_max: float

    @classmethod
    def of(cls, c: Ceiling) -> CeilingM:
        return cls(active_s=c.active_s, hideable_s=c.hideable_s, f=c.f, s_max=c.s_max)


class Headline(_M):
    wall_s: float
    active_s: float
    llm_s: float
    tool_stall_s: float
    human_s: float
    human_permission_s: float
    overhead_s: float
    pct_llm: float
    pct_tool: float
    pct_human: float
    pct_overhead: float
    pct_llm_active: float
    pct_tool_active: float
    critical_path_s: float
    cache_hit_rate: float | None
    tokens: Tokens
    spend_usd: float | None
    spend_inr: float | None = None
    priced_calls: int = 0
    unpriced_calls: int = 0
    amdahl: CeilingM


class SessionRow(_M):
    session_id: str
    is_subagent: bool
    timing_quality: TimingQuality
    started_at: datetime | None
    model: str | None
    n_steps: int
    n_tool_calls: int
    wall_s: float
    llm_s: float
    tool_stall_s: float
    human_prompt_s: float
    human_permission_s: float
    human_s: float
    overhead_s: float
    overhead_frac: float
    missing_llm: int
    missing_tool: int
    critical_path_s: float
    f: float
    s_max: float


class Quantiles(_M):
    n: int
    min: float
    p10: float
    p50: float
    p90: float
    max: float

    @classmethod
    def of(cls, xs: Sequence[float]) -> Quantiles | None:
        if not xs:
            return None
        s = sorted(xs)
        return cls(
            n=len(s),
            min=s[0],
            p10=quantile(s, 0.1),
            p50=quantile(s, 0.5),
            p90=quantile(s, 0.9),
            max=s[-1],
        )


class FitM(_M):
    mu: float
    sigma: float
    ks_d: float
    n: int

    @classmethod
    def of(cls, f: LogNormalFit | None) -> FitM | None:
        return None if f is None else cls(mu=f.mu, sigma=f.sigma, ks_d=f.ks_d, n=f.n)


class ToolRow(_M):
    tool: str
    count: int
    timed: int
    p50_s: float | None
    p90_s: float | None
    p99_s: float | None
    total_s: float
    output_bytes_p50: float | None
    error_rate: float
    denied: int
    cancelled: int
    fit: FitM | None

    @classmethod
    def of(cls, p: ToolProfile) -> ToolRow:
        return cls(
            tool=p.tool,
            count=p.count,
            timed=p.timed,
            p50_s=p.p50_s,
            p90_s=p.p90_s,
            p99_s=p.p99_s,
            total_s=p.total_s,
            output_bytes_p50=p.output_bytes_p50,
            error_rate=p.error_rate,
            denied=p.denied,
            cancelled=p.cancelled,
            fit=FitM.of(p.fit),
        )


class Repeats(_M):
    read_calls: int
    repeat_reads: int
    repeat_s: float
    tests_after_edits: int
    tests_after_edits_s: float


class Opportunity(_M):
    kind: str
    title: str
    seconds: float
    count: int
    fix: str


class Methodology(_M):
    pricing_version: str | None
    notes: list[str]
    inr_per_usd: float | None = None


class CacheKind(_M):
    kind: str
    breaks: int
    missing_tokens: int
    usd_lost: float
    fix: str


class CacheSummary(_M):
    """Usage-level prompt-cache audit (``lookahead.cachelens.usage``)."""

    calls: int
    hit_rate: float | None
    breaks: int
    missing_tokens: int
    usd_lost: float
    by_kind: list[CacheKind]


class ProfileReport(_M):
    lookahead_version: str
    generated_at: datetime
    inputs: Inputs
    headline: Headline
    sessions: list[SessionRow]
    amdahl_distribution: Quantiles | None
    tools: list[ToolRow]
    repeats: Repeats
    opportunities: list[Opportunity]
    warnings: list[str]
    methodology: Methodology
    next_step: str
    cache: CacheSummary | None = None


def is_subagent(s: Session) -> bool:
    return s.parent_session_id is not None or s.meta.get("is_subagent") is True


def _pct(x: float, total: float) -> float:
    return 100.0 * x / total if total > 0 else 0.0


def _tokens(sessions: Sequence[Session]) -> Tokens:
    t = Tokens()
    for s in sessions:
        for step in s.steps:
            lc = step.llm_call
            if lc is None or lc.input_tokens is None:
                continue
            t.llm_calls_with_usage += 1
            t.input += lc.input_tokens
            t.cache_read += lc.cache_read_tokens or 0
            t.cache_write += lc.cache_write_tokens or 0
            t.output += lc.output_tokens or 0
    return t


def _fmt_s(x: float) -> str:
    if x >= 3600:
        return f"{x / 3600:.1f} h"
    if x >= 60:
        return f"{x / 60:.1f} min"
    return f"{x:.1f} s"


def _call_hideable(session: Session) -> dict[str, float]:
    """Per call: ``min(duration, its step's LLM time)``."""
    out: dict[str, float] = {}
    for step in session.steps:
        llm = llm_duration(step.llm_call)
        for c in step.tool_calls:
            d = duration(c)
            if d is not None:
                out[c.call_id] = min(d, llm)
    return out


def _opportunities(
    timed: Sequence[Session], decs: dict[str, Decomposition], profiles: list[ToolProfile]
) -> tuple[list[Opportunity], Repeats]:
    opps: list[Opportunity] = []
    hide: dict[str, float] = {}
    for s in timed:
        hide.update(_call_hideable(s))

    tae = [c for s in timed for c in runs_after_edits(s)]
    tae_durs = sorted(d for c in tae if (d := duration(c)) is not None)
    tae_hide = sum(hide.get(c.call_id, 0.0) for c in tae)
    if tae and tae_hide > 0:
        opps.append(
            Opportunity(
                kind="tests_after_edits",
                title=(
                    f"`run_tests` after edits: {len(tae)} runs, median "
                    f"{_fmt_s(quantile(tae_durs, 0.5)) if tae_durs else 'unknown'}"
                ),
                seconds=tae_hide,
                count=len(tae),
                fix=(
                    "Speculation-eligible: the edit -> test loop has near-deterministic "
                    "arguments, so tests can start in a sandbox while the model is still "
                    "writing its next message."
                ),
            )
        )

    reps = [c for s in timed for c in repeat_reads(s)]
    rep_s = sum(d for c in reps if (d := duration(c)) is not None)
    if reps and rep_s > 0:
        kinds = Counter(c.tool.value for c in reps).most_common(3)
        opps.append(
            Opportunity(
                kind="repeat_reads",
                title=(
                    f"{len(reps)} repeated reads with no write in between ("
                    + ", ".join(f"{k} {n}" for k, n in kinds)
                    + ")"
                ),
                seconds=rep_s,
                count=len(reps),
                fix="A result cache that is invalidated on writes answers these instantly.",
            )
        )

    perm_s = sum(decs[s.session_id].human_permission_s for s in timed if s.session_id in decs)
    perm_n = sum(1 for s in timed for c in s.tool_calls() if c.wait_human_s > 0)
    if perm_s > 0:
        opps.append(
            Opportunity(
                kind="permission_waits",
                title=f"{perm_n} permission prompts held tools for {_fmt_s(perm_s)}",
                seconds=perm_s,
                count=perm_n,
                fix=(
                    "Add allow rules (`permissions.allow` in Claude Code settings) for "
                    "read-only commands you always approve."
                ),
            )
        )

    by_tool: dict[str, float] = {}
    for s in timed:
        for c in s.tool_calls():
            if c.tool in SPECULABLE:
                by_tool[c.tool.value] = by_tool.get(c.tool.value, 0.0) + hide.get(c.call_id, 0)
    prof = {p.tool: p for p in profiles}
    for tool, secs in sorted(by_tool.items(), key=lambda kv: -kv[1])[:2]:
        if secs <= 0:
            continue
        p = prof[tool]
        p50 = _fmt_s(p.p50_s) if p.p50_s is not None else "unknown"
        opps.append(
            Opportunity(
                kind=f"speculate_{tool}",
                title=(
                    f"`{tool}`: {p.count} calls, p50 {p50}, {_fmt_s(p.total_s)} total; "
                    f"{_fmt_s(secs)} could overlap the model's own time"
                ),
                seconds=secs,
                count=p.count,
                fix=(
                    "Speculation candidate: predict the call and run it while the model "
                    "generates (read-only effects only; shell commands need the effect "
                    "classifier first)."
                ),
            )
        )
    opps.sort(key=lambda o: -o.seconds)
    reads = sum(1 for s in timed for c in s.tool_calls() if c.tool in READ_TOOLS)
    return opps[:TOP_OPPORTUNITIES], Repeats(
        read_calls=reads,
        repeat_reads=len(reps),
        repeat_s=rep_s,
        tests_after_edits=len(tae),
        tests_after_edits_s=sum(tae_durs),
    )


USAGE_FIXES: dict[str, str] = {
    "model_switch": "Keep one model per conversation; switching models starts a new cache.",
    "history_rewritten": "Compaction rewrites history; compact less often or earlier in a "
    "long task.",
    "ttl_expiry": "The cache expired during a pause; long pauses cost a full re-write.",
    "unknown": "Cause not visible in usage numbers (system prompt or tool list changed?); "
    "prefix-level traces are needed to tell.",
}


def cache_summary(sessions: Sequence[Session], pricing: Pricing | None) -> CacheSummary:
    audit = audit_sessions(sessions, pricing)
    return CacheSummary(
        calls=audit.calls,
        hit_rate=audit.hit_rate,
        breaks=len(audit.breaks),
        missing_tokens=sum(b.missing_tokens for b in audit.breaks),
        usd_lost=sum(b.usd_lost or 0.0 for b in audit.breaks),
        by_kind=[
            CacheKind(
                kind=k,
                breaks=int(v["breaks"]),
                missing_tokens=int(v["missing_tokens"]),
                usd_lost=v["usd_lost"],
                fix=USAGE_FIXES[k],
            )
            for k, v in audit.by_kind().items()
        ],
    )


def _spend(sessions: Sequence[Session], pricing: Pricing | None) -> tuple[float | None, int, int]:
    if pricing is None:
        return None, 0, 0
    total, priced, unpriced = 0.0, 0, 0
    for s in sessions:
        on = s.started_at.date() if s.started_at else None
        for step in s.steps:
            lc = step.llm_call
            if lc is None or lc.input_tokens is None:
                continue
            c = call_cost(lc, pricing, on)
            if c is None:
                unpriced += 1
            else:
                priced += 1
                total += c
    return (total if priced else None), priced, unpriced


def build_report(
    sessions: Sequence[Session],
    clock: Clock | None = None,
    source: str = "ltf",
    pricing: Pricing | None = None,
    inr_per_usd: float | None = None,
) -> ProfileReport:
    clk = clock or MonotonicClock()
    timed = [s for s in sessions if s.timing_quality != TimingQuality.NONE]
    rows: list[SessionRow] = []
    decs: dict[str, Decomposition] = {}
    top_ceilings: list[Ceiling] = []
    cp_total = 0.0
    for s in timed:
        d = decompose(s)
        if d is None:
            continue
        decs[s.session_id] = d
        c = ceiling(s, d)
        cp = critical_path(s)
        sub = is_subagent(s)
        if not sub:
            top_ceilings.append(c)
            cp_total += cp.length_s
        rows.append(
            SessionRow(
                session_id=s.session_id,
                is_subagent=sub,
                timing_quality=s.timing_quality,
                started_at=s.started_at,
                model=s.model,
                n_steps=len(s.steps),
                n_tool_calls=len(s.tool_calls()),
                wall_s=d.wall_s,
                llm_s=d.llm_s,
                tool_stall_s=d.tool_stall_s,
                human_prompt_s=d.human_prompt_s,
                human_permission_s=d.human_permission_s,
                human_s=d.human_s,
                overhead_s=d.overhead_s,
                overhead_frac=d.overhead_frac,
                missing_llm=d.missing_llm,
                missing_tool=d.missing_tool,
                critical_path_s=cp.length_s,
                f=c.f,
                s_max=c.s_max,
            )
        )
    top = [r for r in rows if not r.is_subagent]
    wall = sum(r.wall_s for r in top)
    llm = sum(r.llm_s for r in top)
    tool = sum(r.tool_stall_s for r in top)
    human = sum(r.human_s for r in top)
    over = sum(r.overhead_s for r in top)
    tokens = _tokens(sessions)
    denom = tokens.input + tokens.cache_read + tokens.cache_write
    profiles = tool_profiles(sessions)
    opps, repeats = _opportunities(timed, decs, profiles)

    spend, priced, unpriced = _spend(sessions, pricing)
    by_timing = Counter(s.timing_quality.value for s in sessions)
    warnings: list[str] = []
    n_over = sum(r.overhead_frac > OVERHEAD_WARN_FRAC for r in rows)
    if n_over:
        warnings.append(
            f"{n_over} of {len(rows)} sessions have overhead above "
            f"{OVERHEAD_WARN_FRAC:.0%} of wall time (unattributed gaps; PRD 6.1 says to "
            "check the parser for these)."
        )
    missing = sum(r.missing_tool for r in rows)
    if missing:
        warnings.append(f"{missing} tool calls have no end time (result never seen).")

    notes = [
        "Time totals use top-level sessions; subagent time is inside its parent's "
        "`subagent` tool call and is not counted twice.",
        "Priority where intervals overlap: LLM > tool > permission wait > waiting for "
        "a prompt; parallel tool calls count once.",
        "Hideable time per step = min(step tool critical path, step LLM time), capped "
        "by measured tool stall. Amdahl ceiling S_max = 1 / (1 - f), with f = hideable "
        "/ active time (wall minus waiting on you).",
        "AskUserQuestion and ExitPlanMode wait for you, so their time is counted as "
        "waiting on you, not tool time.",
    ]
    if pricing is None:
        notes.append("Spend is not shown: no price table was given.")
    else:
        notes.append(
            f"Spend uses pricing.yaml {pricing.label} (prices read from the providers' pages "
            f"on the dates listed there); {unpriced} model calls with an unknown model are "
            "not priced."
        )
    if inr_per_usd:
        notes.append(f"INR at a user-supplied rate of {inr_per_usd:g} INR per USD.")
    if by_timing.get(TimingQuality.APPROXIMATE.value):
        notes.append(
            "approximate timing comes from Claude Code log timestamps: permission-prompt "
            "waits cannot be separated and are counted as tool time (known bias)."
        )
    if by_timing.get(TimingQuality.EXACT.value):
        notes.append("exact timing comes from the hooks recorder (`lookahead hooks`).")
    if by_timing.get(TimingQuality.NONE.value):
        notes.append(f"{by_timing[TimingQuality.NONE.value]} sessions have no timing.")

    if not sessions:
        next_step = (
            "No Claude Code sessions found. Use Claude Code for a while, then run "
            "`lookahead profile` again."
        )
    elif not by_timing.get(TimingQuality.EXACT.value):
        next_step = (
            "Run `lookahead hooks install` for exact timing with permission waits "
            "separated (`lookahead hooks uninstall` restores your settings byte for byte)."
        )
    else:
        next_step = (
            "Exact timing is being recorded. Re-run `lookahead profile --since 7d` after a "
            "week of sessions to see the trend."
        )

    return ProfileReport(
        lookahead_version=__version__,
        generated_at=datetime.fromtimestamp(clk.wall(), tz=UTC),
        inputs=Inputs(
            source=source,
            sessions=len(sessions),
            subagent_sessions=sum(is_subagent(s) for s in sessions),
            untimed_sessions=len(sessions) - len(timed),
            by_timing=dict(sorted(by_timing.items())),
            by_source=dict(sorted(Counter(s.source.value for s in sessions).items())),
        ),
        headline=Headline(
            wall_s=wall,
            active_s=wall - human,
            llm_s=llm,
            tool_stall_s=tool,
            human_s=human,
            human_permission_s=sum(r.human_permission_s for r in top),
            overhead_s=over,
            pct_llm=_pct(llm, wall),
            pct_tool=_pct(tool, wall),
            pct_human=_pct(human, wall),
            pct_overhead=_pct(over, wall),
            pct_llm_active=_pct(llm, wall - human),
            pct_tool_active=_pct(tool, wall - human),
            critical_path_s=cp_total,
            cache_hit_rate=tokens.cache_read / denom if denom else None,
            tokens=tokens,
            spend_usd=spend,
            spend_inr=spend * inr_per_usd if spend is not None and inr_per_usd else None,
            priced_calls=priced,
            unpriced_calls=unpriced,
            amdahl=CeilingM.of(combine(top_ceilings)),
        ),
        sessions=rows,
        amdahl_distribution=Quantiles.of([r.s_max for r in top]),
        tools=[ToolRow.of(p) for p in profiles],
        repeats=repeats,
        opportunities=opps,
        warnings=warnings,
        methodology=Methodology(
            pricing_version=pricing.label if pricing else None,
            notes=notes,
            inr_per_usd=inr_per_usd,
        ),
        cache=cache_summary(sessions, pricing) if tokens.llm_calls_with_usage else None,
        next_step=next_step,
    )


def share_text(r: ProfileReport) -> str:
    """Anonymised plain-text summary: aggregate numbers only, no ids or paths."""
    h = r.headline
    lines = [
        f"Lookahead {r.lookahead_version} profile: {r.inputs.sessions} sessions "
        f"(timing: {', '.join(f'{k} {v}' for k, v in r.inputs.by_timing.items()) or 'none'})",
        f"Agent time {_fmt_s(h.wall_s)} (active {_fmt_s(h.active_s)}): "
        f"waiting on you {h.pct_human:.0f}% of wall; of active time: model "
        f"{h.pct_llm_active:.0f}%, tools {h.pct_tool_active:.0f}%",
        "Prompt-cache hit rate: "
        + (f"{h.cache_hit_rate:.0%}" if h.cache_hit_rate is not None else "unknown"),
        f"Amdahl ceiling for speculation: {h.amdahl.s_max:.2f}x "
        f"(hideable {h.amdahl.f:.1%} of active time)",
    ]
    for o in r.opportunities[:3]:
        lines.append(f"- {o.title}: ~{_fmt_s(o.seconds)}")
    return "\n".join(lines)
