"""Trace-driven simulation (PRD 12, day-11 acceptance): `make sim`.

1. **Fit the latency models** (`lookahead.sim.latency_models`) on the
   owner's Claude Code sessions. These have approximate timing, and every
   result says so.
2. **Scale run.** 10,000 dataset sessions (every test-split session, plus
   a seeded sample of validation sessions) under the EV gate with MIX,
   timed wall to wall. The acceptance criterion is under 30 minutes.
3. **Sweeps** on a seeded sample of test-split sessions:
   - **S1:** speedup against tool-latency scale (x0.25, x1, x4, x16) for
     the EV gate and the oracle, with the Amdahl ceiling;
   - **S2:** the speed-waste frontier over gates (top-1, thresholds
     0.3/0.5/0.7, the EV gate at three risk settings), budgets and the
     oracle.

Writes:
- `data/results/sim/{scale,s1,s2}.parquet` (one row per session and
  configuration);
- `data/results/sim/summary.json`;
- `data/results/sim/latency_models.json`;
- `docs/sim/sim.md`, and `docs/sim/figures/s1_*.svg` and `s2_*.svg`.

    uv run python scripts/simulate.py [--scale-sessions 10000] [--sweep-sessions 1000]
        [--workers 8] [--seed 0]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from lookahead.ltf.io import read_sessions
from lookahead.sim.latency_models import fit_latency_models
from lookahead.sim.replay import SimConfig
from lookahead.sim.sweep import S1_SCALES, S2_CONFIGS, run, s1_configs, summarise
from lookahead.sim.trace import SimSession, stream_sessions
from lookahead.ui import svg

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "results" / "sim"
DOCS = ROOT / "docs" / "sim"
DATASETS = ("nebius_swe_agent", "open_swe_traces")


def rank(seed: int, key: str) -> str:
    return hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load(ids: set[str]) -> list[SimSession]:
    out: list[SimSession] = []
    for name in DATASETS:
        out += list(stream_sessions(DATA / "ltf" / f"{name}.ltf.jsonl", keep=ids.__contains__))
    return sorted(out, key=lambda s: s.session_id)


def write_parquet(rows: list[dict[str, Any]], path: Path) -> None:
    cols = {k: [r[k] for r in rows] for k in rows[0]}
    pq.write_table(pa.table(cols), path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale-sessions", type=int, default=10_000)
    ap.add_argument("--sweep-sessions", type=int, default=1_000)
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--bundle", type=Path, default=DATA / "models" / "8bb8d21b9143b076")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    (DOCS / "figures").mkdir(parents=True, exist_ok=True)
    t_all = time.time()

    log("fitting latency models on the owner's Claude Code sessions")
    lm = fit_latency_models(read_sessions(DATA / "ltf" / "claude_code.ltf.jsonl"))
    (OUT / "latency_models.json").write_text(json.dumps(lm.to_json(), indent=1) + "\n")
    log(f"  {lm.version} ({lm.timing_quality})")

    split = json.loads((DATA / "splits" / "sessions.json").read_text())["split"]
    test = sorted((s for s, v in split.items() if v == "test"), key=lambda s: rank(args.seed, s))
    val = sorted(
        (s for s, v in split.items() if v == "validation"), key=lambda s: rank(args.seed, s)
    )
    # The split file lists a few sessions the ingested traces do not contain, so load
    # a margin and keep exactly the first N present sessions in rank order.
    order = test + val
    want = order[: args.scale_sessions + 200]
    log(f"loading up to {len(want):,} ranked sessions (test first, then validation)")
    loaded = {s.session_id: s for s in load(set(want))}
    pos = {sid: i for i, sid in enumerate(order)}
    sessions = sorted(loaded.values(), key=lambda s: pos[s.session_id])[: args.scale_sessions]
    missing = [sid for sid in want[: len(sessions)] if sid not in loaded]
    tests_loaded = [s for s in sessions if split[s.session_id] == "test"]
    sweep = tests_loaded[: args.sweep_sessions]  # the first N present test sessions, by rank
    n_test = len(tests_loaded)
    log(
        f"  {len(sessions):,} sessions ({n_test:,} test); {len(missing)} listed in the "
        f"splits but absent from the traces; sweep sample {len(sweep):,}"
    )

    def progress(i: int, n: int) -> None:
        log(f"  {i:,}/{n:,}")

    log(f"scale run: {len(sessions):,} sessions, EV gate + MIX, {args.workers} workers")
    t0 = time.time()
    scale_rows = run(
        sessions, [SimConfig("ev", seed=args.seed)], lm, args.bundle, args.workers, progress
    )
    scale_wall = time.time() - t0
    log(f"  done in {scale_wall:.0f} s")
    write_parquet(scale_rows, OUT / "scale.parquet")

    log(f"S1: {len(S1_SCALES)} latency scales x 2 policies on {len(sweep):,} sessions")
    s1_rows = run(sweep, [c for c in s1_configs() if True], lm, args.bundle, args.workers, progress)
    write_parquet(s1_rows, OUT / "s1.parquet")
    log(f"S2: {len(S2_CONFIGS)} configurations on {len(sweep):,} sessions")
    s2_cfgs = [
        SimConfig(
            c.name,
            c.predictor,
            c.gate,
            c.latency_scale,
            c.max_concurrent,
            c.cpu_per_min,
            c.cache,
            c.coherence,
            c.risk_aversion,
            args.seed,
        )
        for c in S2_CONFIGS
    ]
    s2_rows = run(sweep, s2_cfgs, lm, args.bundle, args.workers, progress)
    write_parquet(s2_rows, OUT / "s2.parquet")

    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    summary = {
        "provenance": {
            "script": "scripts/simulate.py",
            "git_commit": commit,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
            "machine": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPUs",
            "workers": args.workers,
            "seed": args.seed,
            "bundle": args.bundle.name,
            "latency_models": lm.version,
            "latency_timing": lm.timing_quality,
            "scale_sessions": len(sessions),
            "scale_test_sessions": n_test,
            "split_ids_absent_from_traces": len(missing),
            "sweep_sessions": len(sweep),
            "wall_s": round(time.time() - t_all, 1),
        },
        "scale": {
            "wall_s": round(scale_wall, 1),
            "under_30_min": scale_wall < 1800,
            **summarise(scale_rows, seed=args.seed)["ev"],
        },
        "s1": summarise(s1_rows, seed=args.seed),
        "s2": summarise(s2_rows, seed=args.seed),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    render(summary)
    total = time.time() - t_all
    log(f"wrote {OUT.relative_to(ROOT)} and {DOCS.relative_to(ROOT)}; total {total:.0f} s")
    return 0


def render(s: dict[str, Any]) -> None:
    p = s["provenance"]
    sc = s["scale"]
    lines = [
        "# Trace-driven simulation (day 11)",
        "",
        "Generated by `make sim` (`scripts/simulate.py`); do not edit by hand. "
        f"Commit `{p['git_commit']}`, {p['machine']}, {p['workers']} workers, seed {p['seed']}, "
        f"predictor bundle `{p['bundle']}` (online learning off), latency models "
        f"`{p['latency_models']}`.",
        "",
        f"**Timing caveat.** Latency models are fitted on **{p['latency_timing']}** timing (the "
        "owner's Claude Code sessions; permission waits sit inside tool time) and every dataset "
        "session's tool and LLM times are draws from them (the datasets record no timing). "
        "Dataset LLM steps use the pooled model, fitted on Claude models. Treat absolute speedups "
        "as provisional until exact-timing data exists and the day-13 validation (E9) is done.",
        "",
        "## Scale run (acceptance)",
        "",
        f"{sc['sessions']:,} sessions simulated in **{sc['wall_s']:.0f} s** "
        f"(budget 1,800 s: **{sc['under_30_min']}**), EV gate + MIX. Median speedup "
        f"{sc['speedup_median']:.4f} [{sc['speedup_median_ci95'][0]:.4f}, "
        f"{sc['speedup_median_ci95'][1]:.4f}], aggregate {sc['speedup_aggregate']:.4f}, "
        f"Amdahl ceiling {sc['ceiling_aggregate']:.4f} ({100 * sc['fraction_of_ceiling']:.1f}% "
        f"of it achieved), coverage {sc['coverage']:.3f}, accuracy {sc['accuracy']:.3f}, "
        f"stale hits **{sc['stale_hits']}**.",
        "",
    ]

    def table(title: str, rows: dict[str, Any]) -> list[str]:
        out = [
            f"## {title}",
            "",
            "| config | sessions | median speedup [95% CI] | aggregate | ceiling | % of ceiling | "
            "coverage | accuracy | issued | CPU-s wasted / s saved | stale |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name, r in rows.items():
            w = r["wasted_per_saved_s"]
            out.append(
                f"| {name} | {r['sessions']:,} | {r['speedup_median']:.4f} "
                f"[{r['speedup_median_ci95'][0]:.4f}, {r['speedup_median_ci95'][1]:.4f}] | "
                f"{r['speedup_aggregate']:.4f} | {r['ceiling_aggregate']:.4f} | "
                f"{100 * r['fraction_of_ceiling']:.1f} | {r['coverage']:.3f} | "
                f"{r['accuracy']:.3f} | "
                f"{r['issued']:,} | {'n/a' if w is None else f'{w:.2f}'} | {r['stale_hits']} |"
            )
        return [*out, ""]

    lines += table("S1: speedup vs tool-latency scale", s["s1"])
    lines += ["![S1](figures/s1_speedup_vs_latency.svg)", ""]
    lines += table("S2: speed-waste frontier (latency scale x1)", s["s2"])
    lines += ["![S2](figures/s2_frontier.svg)", ""]
    (DOCS / "sim.md").write_text("\n".join(lines))

    svg.standalone()
    try:
        labels = [f"x{x:g}" for x in S1_SCALES]
        series = {
            "EV gate + MIX": [s["s1"][f"ev@x{x:g}"]["speedup_aggregate"] for x in S1_SCALES],
            "oracle": [s["s1"][f"oracle@x{x:g}"]["speedup_aggregate"] for x in S1_SCALES],
            "Amdahl ceiling": [s["s1"][f"ev@x{x:g}"]["ceiling_aggregate"] for x in S1_SCALES],
        }
        (DOCS / "figures" / "s1_speedup_vs_latency.svg").write_text(
            svg.lines(
                series,
                labels,
                "S1: aggregate speedup vs tool-latency scale",
                "tool-latency scale (x recorded or drawn durations)",
                bottom=1.0,
            )
            + "\n"
        )
        pts = [
            (n, r["cpu_wasted_s"] / max(r["sessions"], 1), r["speedup_aggregate"])
            for n, r in s["s2"].items()
        ]
        (DOCS / "figures" / "s2_frontier.svg").write_text(
            svg.scatter(
                pts,
                "S2: speed vs waste (latency scale x1)",
                "CPU-seconds wasted per session",
                "aggregate speedup",
            )
            + "\n"
        )
    finally:
        svg.standalone("")


if __name__ == "__main__":
    raise SystemExit(main())
