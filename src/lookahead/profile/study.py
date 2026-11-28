"""Measurement study (PRD 6.5): T1 and figures F1-F6 from data on disk.

Inputs are timed sessions (Claude Code logs, LTF) and the compacted public
datasets (``<parquet>/<source>/{sessions,tool_calls}.parquet``). Every number
in the generated ``study.md`` comes from :class:`StudyResult`, which is also
written as JSON next to the other results. Dataset trajectories carry **no
timing**: they appear only in T1, F4 and F5, and every caption says so.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from lookahead.cachelens.pricing import Pricing
from lookahead.cachelens.usage import audit_session
from lookahead.ltf.schema import Session, TimingQuality
from lookahead.profile.amdahl import ceiling
from lookahead.profile.decompose import decompose
from lookahead.profile.report import is_subagent
from lookahead.profile.sequences import entropy_profile, row_normalised, transitions
from lookahead.profile.tools import duration, quantile
from lookahead.ui import svg

KS = (0, 1, 2, 3, 4)
F2_MAX_TOOLS = 8


@dataclass
class TableRow:
    source: str
    sessions: int
    steps: int
    tool_calls: int
    repos: int
    models: int
    timing: dict[str, int]
    licence: str


@dataclass
class StudyResult:
    provenance: dict[str, Any]
    t1: list[TableRow] = field(default_factory=list)
    f1: dict[str, dict[str, float]] = field(default_factory=dict)
    f2: dict[str, dict[str, Any]] = field(default_factory=dict)
    f3: dict[str, Any] = field(default_factory=dict)
    f4: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    f5: dict[str, dict[str, Any]] = field(default_factory=dict)
    f6: dict[str, Any] = field(default_factory=dict)
    # raw series for figures (not in JSON)
    _f2_series: dict[str, list[float]] = field(default_factory=dict, repr=False)
    _f3_series: list[float] = field(default_factory=list, repr=False)
    _f6_series: list[float] = field(default_factory=list, repr=False)

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        for k in [k for k in d if k.startswith("_")]:
            del d[k]
        return d


# -- loading -------------------------------------------------------------------------


@dataclass
class DatasetSource:
    name: str
    sessions: list[dict[str, Any]]
    sequences: dict[str, list[str]]


def load_parquet_source(name: str, directory: Path) -> DatasetSource:
    """Session rows and per-session tool sequences (file order) of one source."""
    cols = ["session_id", "n_steps", "n_tool_calls", "timing_quality", "licence", "repo_id",
            "model", "meta_json"]  # fmt: skip
    sessions = pq.read_table(directory / "sessions.parquet", columns=cols).to_pylist()
    seqs: dict[str, list[str]] = {}
    pf = pq.ParquetFile(directory / "tool_calls.parquet")
    for batch in pf.iter_batches(columns=["session_id", "tool"], batch_size=200_000):
        d = batch.to_pydict()
        for sid, tool in zip(d["session_id"], d["tool"], strict=True):
            seqs.setdefault(sid, []).append(tool)
    return DatasetSource(name, sessions, seqs)


def scaffold_of(row: dict[str, Any]) -> str:
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except json.JSONDecodeError:
        return "unknown"
    return str(meta.get("scaffold") or "unknown")


# -- computation -----------------------------------------------------------------------


def _t1_dataset(src: DatasetSource) -> TableRow:
    licences = Counter(str(r["licence"]) for r in src.sessions)
    return TableRow(
        source=src.name,
        sessions=len(src.sessions),
        steps=sum(int(r["n_steps"]) for r in src.sessions),
        tool_calls=sum(int(r["n_tool_calls"]) for r in src.sessions),
        repos=len({r["repo_id"] for r in src.sessions}),
        models=len({r["model"] for r in src.sessions if r["model"]}),
        timing=dict(Counter(str(r["timing_quality"]) for r in src.sessions)),
        licence=", ".join(sorted(licences)),
    )


def _t1_sessions(name: str, sessions: Sequence[Session]) -> TableRow:
    return TableRow(
        source=name,
        sessions=len(sessions),
        steps=sum(len(s.steps) for s in sessions),
        tool_calls=sum(len(s.tool_calls()) for s in sessions),
        repos=len({s.repo_id for s in sessions}),
        models=len(
            {lc.model for s in sessions for st in s.steps if (lc := st.llm_call) and lc.model}
        ),
        timing=dict(Counter(s.timing_quality.value for s in sessions)),
        licence="owner's own logs (not redistributed)",
    )


def _entropy_rows(seqs: Iterable[Sequence[str]]) -> list[dict[str, Any]]:
    return [asdict(p) for p in entropy_profile(seqs, KS)]


def build_study(
    timed: Sequence[Session],
    timed_name: str,
    datasets: Sequence[DatasetSource],
    pricing: Pricing,
    provenance: dict[str, Any],
) -> StudyResult:
    res = StudyResult(provenance=provenance)
    timed = [s for s in timed if s.timing_quality != TimingQuality.NONE]
    top = [s for s in timed if not is_subagent(s)]

    # T1
    if timed:
        res.t1.append(_t1_sessions(timed_name, timed))
    res.t1 += [_t1_dataset(d) for d in datasets]

    # F1 (top-level sessions only; subagent time is inside the parent)
    if top:
        acc: dict[str, float] = dict.fromkeys(
            ("wall_s", "llm_s", "tool_stall_s", "human_s", "overhead_s"), 0.0
        )
        for s in top:
            d = decompose(s)
            if d is None:
                continue
            acc["wall_s"] += d.wall_s
            acc["llm_s"] += d.llm_s
            acc["tool_stall_s"] += d.tool_stall_s
            acc["human_s"] += d.human_s
            acc["overhead_s"] += d.overhead_s
        active = acc["wall_s"] - acc["human_s"]
        res.f1[timed_name] = {
            **acc,
            "sessions": float(len(top)),
            "pct_human_of_wall": 100 * acc["human_s"] / acc["wall_s"] if acc["wall_s"] else 0.0,
            "pct_llm_of_active": 100 * acc["llm_s"] / active if active else 0.0,
            "pct_tool_of_active": 100 * acc["tool_stall_s"] / active if active else 0.0,
            "pct_overhead_of_active": 100 * acc["overhead_s"] / active if active else 0.0,
        }

    # F2 (tool latency per canonical tool, timed calls)
    durs: dict[str, list[float]] = {}
    for s in timed:
        for c in s.tool_calls():
            v = duration(c)
            if v is not None:
                durs.setdefault(c.tool.value, []).append(v)
    for tool, xs in sorted(durs.items(), key=lambda kv: -len(kv[1]))[:F2_MAX_TOOLS]:
        xs.sort()
        res.f2[tool] = {
            "n": len(xs),
            "p50_s": quantile(xs, 0.5),
            "p90_s": quantile(xs, 0.9),
            "p99_s": quantile(xs, 0.99),
        }
        res._f2_series[tool] = xs

    # F3 (Amdahl ceiling per top-level session)
    smax = []
    for s in top:
        d = decompose(s)
        if d is not None:
            smax.append(ceiling(s, d).s_max)
    res._f3_series = smax
    if smax:
        ss = sorted(smax)
        res.f3 = {
            "n": len(ss),
            "min": ss[0],
            "p50": quantile(ss, 0.5),
            "p90": quantile(ss, 0.9),
            "max": ss[-1],
        }

    # F4 + F5
    groups: dict[str, list[list[str]]] = {}
    if timed:
        groups[timed_name] = [[c.tool.value for c in s.tool_calls()] for s in timed]
    for ds in datasets:
        groups[ds.name] = list(ds.sequences.values())
        by_scaffold: dict[str, list[list[str]]] = {}
        sc = {r["session_id"]: scaffold_of(r) for r in ds.sessions}
        if len(set(sc.values())) > 1:
            for sid, seq in ds.sequences.items():
                by_scaffold.setdefault(sc.get(sid, "unknown"), []).append(seq)
            for name, seqs in sorted(by_scaffold.items()):
                groups[f"{ds.name}: {name}"] = seqs
    for name, seqs in groups.items():
        res.f4[name] = _entropy_rows(seqs)
    for name in [timed_name] * bool(timed) + [ds.name for ds in datasets]:
        counts = transitions(groups[name])
        labels = sorted({t for pair in counts for t in pair})
        res.f5[name] = {
            "labels": labels,
            "matrix": row_normalised(counts, labels),
            "pairs": sum(counts.values()),
            "top": [
                {
                    "from": a,
                    "to": b,
                    "count": c,
                    "p": c / sum(v for (x, _), v in counts.items() if x == a),
                }
                for (a, b), c in counts.most_common(8)
            ],
        }

    # F6 (prompt cache, usage level)
    rates, kinds = [], Counter[str]()
    lost_tokens, lost_usd, breaks = 0, 0.0, 0
    for s in timed:
        a = audit_session(s, pricing)
        if a.hit_rate is not None:
            rates.append(a.hit_rate)
        for b in a.breaks:
            kinds[b.kind] += 1
            lost_tokens += b.missing_tokens
            lost_usd += b.usd_lost or 0.0
            breaks += 1
    res._f6_series = rates
    if rates:
        rs = sorted(rates)
        res.f6 = {
            "sessions": len(rs),
            "hit_rate_p10": quantile(rs, 0.1),
            "hit_rate_p50": quantile(rs, 0.5),
            "hit_rate_p90": quantile(rs, 0.9),
            "breaks": breaks,
            "breaks_by_kind": dict(kinds.most_common()),
            "tokens_rewritten": lost_tokens,
            "usd_lost": lost_usd,
            "pricing_version": pricing.label,
        }
    return res


# -- rendering ---------------------------------------------------------------------------

NO_TIMING = (
    "Public dataset trajectories have **no timing**; they are used only for "
    "sequence statistics here."
)


def _pct(x: float) -> str:
    return f"{x:.1f}%"


def render(res: StudyResult, timed_name: str, figures: Path) -> str:
    """Write SVG figures into ``figures`` and return ``study.md`` text."""
    figures.mkdir(parents=True, exist_ok=True)
    svg.standalone()
    try:
        files: dict[str, str] = {}
        if res.f1:
            files["f1_breakdown.svg"] = svg.session_bars(
                [
                    (
                        name,
                        [
                            ("model", v["llm_s"], "c-llm"),
                            ("tools", v["tool_stall_s"], "c-tool"),
                            ("waiting on you", v["human_s"], "c-human"),
                            ("other", v["overhead_s"], "c-over"),
                        ],
                    )
                    for name, v in res.f1.items()
                ],
                "F1 wall-time breakdown per source",
            )
        if res._f2_series:
            files["f2_tool_latency_cdf.svg"] = svg.cdf_multi(
                res._f2_series, "F2 tool latency CDFs", "execution time (s, log scale)"
            )
        if res._f3_series:
            files["f3_amdahl_cdf.svg"] = svg.cdf(
                res._f3_series, "F3 CDF of the per-session Amdahl ceiling", "S_max (x)"
            )
        if res.f4:
            files["f4_entropy.svg"] = svg.lines(
                {n: [p["bits"] for p in pts] for n, pts in res.f4.items()},
                [f"k={k}" for k in KS],
                "F4 H(next tool | last k tools)",
                "bits (plug-in estimate)",
            )
        for i, (name, f5) in enumerate(res.f5.items()):
            files[f"f5_transitions_{i}.svg"] = svg.heatmap(
                f5["labels"], f5["matrix"], f"F5 transitions: {name}"
            )
        if res._f6_series:
            files["f6_cache_hit_cdf.svg"] = svg.cdf(
                res._f6_series, "F6 per-session prompt-cache hit rate", "cache hit rate"
            )
    finally:
        svg.standalone("")
    for fname, text in files.items():
        (figures / fname).write_text(text + "\n", encoding="utf-8")
    return _markdown(res, timed_name, sorted(files), figures.name)


def _markdown(res: StudyResult, timed_name: str, files: list[str], fig_dir: str) -> str:
    p = res.provenance
    L: list[str] = [
        "# Measurement study",
        "",
        "Generated by `make study` (`scripts/build_study.py`); do not edit by hand.",
        f"Generated {p.get('generated_at')} from commit `{p.get('git_commit')}`, data manifest "
        f"sha256 `{str(p.get('manifest_sha256'))[:12]}`, pricing `{p.get('pricing_version')}`. "
        f"All numbers are also in `{p.get('results_file')}`.",
        "",
        "## T1. Data",
        "",
        "| source | sessions | steps | tool calls | repos | models | timing | licence |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in res.t1:
        timing = ", ".join(f"{k} {v}" for k, v in sorted(r.timing.items()))
        L.append(
            f"| {r.source} | {r.sessions:,} | {r.steps:,} | {r.tool_calls:,} | {r.repos:,} | "
            f"{r.models} | {timing} | {r.licence} |"
        )
    L += ["", NO_TIMING, ""]

    def fig(name: str) -> None:
        if name in files:
            L.extend([f"![{name}]({fig_dir}/{name})", ""])

    L += ["## F1. Where the time goes", ""]
    if res.f1:
        fig("f1_breakdown.svg")
        L += [
            "| source | sessions | wall h | waiting on you (of wall) | model (of active) "
            "| tools (of active) | other (of active) |",
            "|---|---|---|---|---|---|---|",
        ]
        for name, v in res.f1.items():
            L.append(
                f"| {name} | {int(v['sessions'])} | {v['wall_s'] / 3600:.2f} | "
                f"{_pct(v['pct_human_of_wall'])} | {_pct(v['pct_llm_of_active'])} | "
                f"{_pct(v['pct_tool_of_active'])} | {_pct(v['pct_overhead_of_active'])} |"
            )
        L += [
            "",
            f"Caption: {timed_name} sessions only, **approximate** timing from log "
            "timestamps (permission-prompt waits are inside tool time). A single developer's "
            "sessions, most of them building this repository: not a population estimate. No "
            "exact-timing (hooks) sessions exist yet.",
            "",
        ]
    else:
        L += ["No timed sessions.", ""]

    L += ["## F2. Tool latency", ""]
    if res.f2:
        fig("f2_tool_latency_cdf.svg")
        L += ["| tool | n | p50 s | p90 s | p99 s |", "|---|---|---|---|---|"]
        for tool, v in res.f2.items():
            L.append(
                f"| `{tool}` | {v['n']} | {v['p50_s']:.2f} | {v['p90_s']:.2f} | {v['p99_s']:.2f} |"
            )
        L += ["", f"Caption: {timed_name}, approximate timing; execution time only.", ""]

    L += ["## F3. Amdahl ceiling", ""]
    if res.f3:
        fig("f3_amdahl_cdf.svg")
        f3 = res.f3
        L += [
            f"Over {f3['n']} sessions the ceiling S_max = 1/(1-f) ranges {f3['min']:.3f}x to "
            f"{f3['max']:.3f}x (median {f3['p50']:.3f}x), with f = hideable tool time / active "
            "time (ADR 0014). Simulated ceilings for the datasets need fitted latency models "
            "(day 11) and are not included.",
            "",
        ]

    L += ["## F4. Next-tool predictability", ""]
    fig("f4_entropy.svg")
    L += ["| source | " + " | ".join(f"H, k={k}" for k in KS) + " | events | contexts at k=4 |",
          "|---" * (len(KS) + 3) + "|"]  # fmt: skip
    for name, pts in res.f4.items():
        L.append(
            f"| {name} | "
            + " | ".join(f"{pt['bits']:.3f}" for pt in pts)
            + f" | {pts[0]['events']:,} | {pts[-1]['contexts']:,} |"
        )
    L += [
        "",
        "Caption: conditional entropy of the next canonical tool given the last k tools, "
        "bits, plug-in estimate (biased low for sparse contexts; Miller-Madow values are in "
        "the results JSON). All sources; " + NO_TIMING.lower(),
        "",
        "## F5. Tool transitions",
        "",
    ]
    for i, (name, f5) in enumerate(res.f5.items()):
        fig(f"f5_transitions_{i}.svg")
        tops = "; ".join(f"{t['from']} -> {t['to']} {t['p']:.0%}" for t in f5["top"][:5])
        L += [f"{name}: {f5['pairs']:,} transitions. Most frequent: {tops}.", ""]
    L += ["Caption: row-normalised P(next | current) between canonical tools.", ""]

    L += ["## F6. Prompt cache", ""]
    if res.f6:
        fig("f6_cache_hit_cdf.svg")
        f6 = res.f6
        kinds = ", ".join(f"{k} {v}" for k, v in f6["breaks_by_kind"].items()) or "none"
        L += [
            f"Per-session cache hit rate: median {f6['hit_rate_p50']:.1%} (p10 "
            f"{f6['hit_rate_p10']:.1%}, p90 {f6['hit_rate_p90']:.1%}) over {f6['sessions']} "
            f"sessions. Breaks: {f6['breaks']} ({kinds}); {f6['tokens_rewritten']:,} tokens "
            f"written again, about ${f6['usd_lost']:.2f} at list prices "
            f"(`{f6['pricing_version']}`).",
            "",
            f"Caption: {timed_name}, usage-level analysis (PRD 11.1). The reference agent's "
            "prefix-level data arrives on day 12.",
            "",
        ]
    return "\n".join(L)
