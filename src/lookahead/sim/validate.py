"""Simulator validation against live replays (PRD 12.5, experiment E9).

For each workbench task, the simulator replays the **baseline trace** (the
LTF of the task's ``off`` replay, exact timing) under the configuration of
a live replay. Its prediction is then compared with what the live replay
measured on the same machine.

Configurations, matched to ``bench.run``:

| Live | Simulated |
| --- | --- |
| ``on`` (bundle MIX, online, EV gate) | ``SimConfig(predictor="MIX", gate="ev")``, online MIX |
| ``oracle`` (next recorded command, top-1) | ``SimConfig(predictor="oracle", gate="top1")`` |

Per task and configuration:
- **reduction:** ``1 - config wall / off wall`` (live: medians over
  repetitions; simulated: ``1 - sim_s / baseline_s``);
- **reduction gap:** simulated minus live reduction, in percentage points;
- **relative error:** ``|simulated - live| / |live|`` of the reduction, the
  PRD's measure. It is undefined (``None``) when the live reduction is 0,
  and unstable when it is near 0, so the gap is reported too;
- **hits:** live engine hits + partial hits (median over repetitions)
  against simulated hits + partial hits. Hit error is
  ``|sim - live| / max(live, 1)``.

The acceptance (PRD 12.5) is a median relative error of the reduction of
at most 10%, and hit counts within 15%. If it is not met, the gap is
reported (Day 13 row of PRD 18).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any

from lookahead.bench.stats import run_time
from lookahead.sim.latency_models import LatencyModels
from lookahead.sim.replay import SimConfig, simulate
from lookahead.sim.trace import SimSession, stream_sessions

SIM_CONFIGS: dict[str, SimConfig] = {
    "on": SimConfig(name="on", predictor="MIX", gate="ev"),
    "oracle": SimConfig(name="oracle", predictor="oracle", gate="top1"),
}
REL_ERR_MAX = 0.10
HIT_ERR_MAX = 0.15


@dataclass(frozen=True)
class Comparison:
    task: str
    config: str
    live_off_s: float
    live_cfg_s: float
    live_reduction: float
    sim_baseline_s: float
    sim_s: float
    sim_reduction: float
    gap_pp: float
    rel_err: float | None
    live_hits: int
    sim_hits: int
    hit_err: float
    stale_hits: int


def _live(rows: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], tuple[float, int]]:
    """(task, config) -> (median wall s, median hits + partial hits)."""
    acc: dict[tuple[str, str], list[tuple[float, int]]] = {}
    for r in rows:
        if r.get("kind") != "replay" or "error" in r:
            continue
        m = r.get("metrics") or {}
        hits = int(m.get("hits", 0)) + int(m.get("partial_hits", 0))
        acc.setdefault((r["task"], r["config"]), []).append((run_time(r), hits))
    return {k: (median(w for w, _ in v), round(median(h for _, h in v))) for k, v in acc.items()}


def baseline_session(ltf: Path) -> SimSession:
    sessions = list(stream_sessions(ltf))
    if len(sessions) != 1:
        raise ValueError(f"{ltf}: expected one session, found {len(sessions)}")
    return sessions[0]


def compare(
    rows: Iterable[Mapping[str, Any]],
    baselines: Mapping[str, SimSession],
    latency: LatencyModels,
    predictor_factory: Callable[[str], Any] | None,
    configs: Sequence[str] = ("on", "oracle"),
) -> list[Comparison]:
    live = _live(rows)
    out: list[Comparison] = []
    for task in sorted(baselines):
        if (task, "off") not in live:
            continue
        off_s, _ = live[(task, "off")]
        for name in configs:
            if (task, name) not in live:
                continue
            cfg_s, live_hits = live[(task, name)]
            cfg = SIM_CONFIGS[name]
            factory = predictor_factory if cfg.predictor not in ("oracle", "none") else None
            r = simulate(baselines[task], cfg, latency, factory)
            live_red = 1 - cfg_s / off_s
            sim_red = 1 - r.sim_s / r.baseline_s if r.baseline_s > 0 else 0.0
            sim_hits = r.hits + r.partial_hits
            out.append(
                Comparison(
                    task=task,
                    config=name,
                    live_off_s=off_s,
                    live_cfg_s=cfg_s,
                    live_reduction=live_red,
                    sim_baseline_s=r.baseline_s,
                    sim_s=r.sim_s,
                    sim_reduction=sim_red,
                    gap_pp=100 * (sim_red - live_red),
                    rel_err=abs(sim_red - live_red) / abs(live_red) if live_red != 0 else None,
                    live_hits=live_hits,
                    sim_hits=sim_hits,
                    hit_err=abs(sim_hits - live_hits) / max(live_hits, 1),
                    stale_hits=r.stale_hits,
                )
            )
    return out


@dataclass(frozen=True)
class Verdict:
    config: str
    n_tasks: int
    median_rel_err: float | None
    n_rel_defined: int
    median_abs_gap_pp: float
    hits_within: int
    passed: bool


def verdicts(cs: Sequence[Comparison]) -> list[Verdict]:
    out = []
    for name in sorted({c.config for c in cs}):
        sub = [c for c in cs if c.config == name]
        rel = [c.rel_err for c in sub if c.rel_err is not None]
        med = median(rel) if rel else None
        within = sum(1 for c in sub if c.hit_err <= HIT_ERR_MAX)
        ok = med is not None and med <= REL_ERR_MAX and within == len(sub)
        out.append(
            Verdict(
                config=name,
                n_tasks=len(sub),
                median_rel_err=med,
                n_rel_defined=len(rel),
                median_abs_gap_pp=median(abs(c.gap_pp) for c in sub),
                hits_within=within,
                passed=ok,
            )
        )
    return out
