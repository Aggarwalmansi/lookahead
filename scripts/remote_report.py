"""The remote-tool experiment (docs/REMOTE_EXPERIMENT_DESIGN.md).

    uv run python scripts/remote_report.py run --shard 0   # and --shard 1, in parallel
    uv run python scripts/remote_report.py attacks
    uv run python scripts/remote_report.py render

``run`` and ``attacks`` write to ``data/results/bench/remote/``; ``render``
applies the decision rule and writes ``docs/bench/remote.md``. The settings
below were fixed before the first scored run.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import random
import statistics
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from lookahead.bench import remote, remote_attacks
from lookahead.engine.predictor import BundleSource
from lookahead.engine.types import CandidateSource
from lookahead.predict.runtime import load_bundle

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data/results/bench/remote"
RUNS = ROOT / "data/bench/results/runs.jsonl"
SEED = 20261224
DELAYS = ("fixed:0.1", "fixed:0.3", "fixed:1", "fixed:3", "lognormal:1:0.8")
GAPS = ("5 s", "workbench")
PRIMARY = ("fixed:1", "5 s")
N_PRIMARY, N_OTHER = 40, 12
N_ATTACKS = 100
GO_LOW = 1.05
#: The timing is valid if `off` sessions take at most this much longer than their waits.
MAX_OVERHEAD = 0.03
#: Files that define the experiment; their hash is stored with every result.
FROZEN = (
    "docs/REMOTE_EXPERIMENT_DESIGN.md",
    "scripts/remote_report.py",
    "src/lookahead/bench/remote.py",
    "src/lookahead/bench/remote_attacks.py",
    "src/lookahead/bench/remote_server.py",
    "src/lookahead/engine/prompt_items.py",
)


def frozen_hash() -> str:
    h = hashlib.sha256()
    for f in FROZEN:
        h.update((ROOT / f).read_bytes())
    return h.hexdigest()[:16]


def workbench_gaps() -> list[float]:
    """Mean model seconds per step of every recorded ``off`` run."""
    rows = [json.loads(line) for line in RUNS.read_text().splitlines()]
    return [r["llm_s"] / r["steps"] for r in rows if r.get("config") == "off" and r.get("steps")]


def cells() -> list[tuple[str, str, int]]:
    return [
        (d, g, N_PRIMARY if (d, g) == PRIMARY else N_OTHER) for g in GAPS for d in DELAYS
    ]  # fmt: skip


def plan(delay: str, gap: str, n: int) -> list[Any]:
    pool = workbench_gaps()
    out = []
    for w in remote.WORKLOADS:
        for s in remote.generate(w, n, SEED):
            rng = random.Random(f"{SEED}:{s.id}:gaps")
            gaps = [5.0 if gap == "5 s" else rng.choice(pool) for _ in s.calls]
            out += [(s, gap, c, gaps) for c in remote.CONFIGS]
    random.Random(SEED).shuffle(out)
    return out


def bundle_path() -> Path:
    return max((ROOT / "data/models").iterdir(), key=lambda p: p.stat().st_mtime)


async def run(shard: int) -> None:
    bundle = load_bundle(bundle_path())

    def today(repo: str) -> CandidateSource:
        return BundleSource(bundle.predictor(model="MIX"), "claude-code", repo)

    # Shard 0 is the primary cell alone; shard 1 is everything else, by delay.
    mine = [c for c in cells() if (c[:2] == PRIMARY) == (shard == 0)]
    h = frozen_hash()
    for delay in dict.fromkeys(c[0] for c in mine):
        jobs = [p for d, g, n in mine if d == delay for p in plan(d, g, n)]
        rows = await remote.run_group(delay, jobs, today)
        OUT.mkdir(parents=True, exist_ok=True)
        name = f"{shard}-{delay.replace(':', '_')}.json"
        meta = {"frozen": h, "bundle": bundle_path().name, "date": str(dt.date.today())}
        (OUT / name).write_text(json.dumps({"meta": meta, "rows": rows}))
        print(f"{delay}: {len(rows)} sessions", flush=True)


async def attacks() -> None:
    with tempfile.TemporaryDirectory(prefix="lookahead-atk-") as tmp:
        rows = await remote_attacks.run_attacks(
            remote_attacks.sample(N_ATTACKS, SEED), Path(tmp).resolve()
        )
    OUT.mkdir(parents=True, exist_ok=True)
    res = {"meta": {"frozen": frozen_hash()}, "summary": remote_attacks.summarize(rows)}
    (OUT / "attacks.json").write_text(json.dumps({**res, "rows": rows}))
    print(res["summary"])


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for delay, gap, _ in cells():
        for w in remote.WORKLOADS:
            by = {
                c: sorted(
                    (r for r in rows if (r["delay"], r["gap"], r["workload"], r["config"])
                     == (delay, gap, w, c)),
                    key=lambda r: r["session"],
                )
                for c in remote.CONFIGS
            }  # fmt: skip
            off = [r["seconds"] for r in by["off"]]
            ahead = sum(off) / (sum(off) - sum(r["hideable_s"] for r in by["off"]))
            for c in remote.CONFIGS[1:]:
                on = by[c]
                assert [r["session"] for r in on] == [r["session"] for r in by["off"]]
                sec = [r["seconds"] for r in on]
                lo, hi = remote.bootstrap_speedup(off, sec)
                calls = sum(r["remote_calls"] for r in on)
                refused: Counter[str] = Counter()
                for r in on:
                    refused.update(r["refused"])
                out.append({
                    "delay": delay, "gap": gap, "workload": w, "config": c, "n": len(on),
                    "speedup": remote.aggregate_speedup(off, sec), "lo": lo, "hi": hi,
                    "early": sum(r["hit"] + r["partial"] for r in on) / calls,
                    "extra": (sum(r["sent"] for r in on) - calls) / calls,
                    "wrong": sum(r["wrong"] for r in on), "one_ahead": ahead,
                    "refused": dict(refused),
                })  # fmt: skip
    return out


def render() -> None:
    files = sorted(OUT.glob("[01]-*.json"))
    docs = [json.loads(f.read_text()) for f in files]
    atk = json.loads((OUT / "attacks.json").read_text())
    hashes = {d["meta"]["frozen"] for d in [*docs, atk]}
    if len(hashes) != 1:
        raise SystemExit(f"results come from different versions: {hashes}")
    rows = [r for d in docs for r in d["rows"]]
    want = sum(n for *_, n in cells()) * len(remote.WORKLOADS) * len(remote.CONFIGS)
    if len(rows) != want:
        raise SystemExit(f"{len(rows)} sessions, expected {want}")
    off = [r for r in rows if r["config"] == "off"]
    overhead = max(
        statistics.median(r["seconds"] / r["sleep_s"] - 1 for r in off if r["delay"] == d)
        for d in DELAYS
    )
    if overhead > MAX_OVERHEAD:
        raise SystemExit(f"timing not valid: overhead {overhead:.1%}")
    cs = summarize(rows)
    a = atk["summary"]
    main = next(c for c in cs if (c["delay"], c["gap"], c["workload"], c["config"])
                == (*PRIMARY, "named", "prompt"))  # fmt: skip
    wrong = sum(r["wrong"] for r in rows)
    valid = a["naive_leaked"] == a["attacks"] and a["policy_named_early"] > 0
    go = main["lo"] >= GO_LOW and wrong == 0 and a["policy_leaked"] == 0 and valid
    result = {
        "meta": {**docs[0]["meta"], "sessions": len(rows), "seed": SEED},
        "primary": main, "wrong": wrong, "overhead": overhead, "attacks": a, "go": go, "cells": cs,
    }  # fmt: skip
    (ROOT / "data/results/bench/remote.json").write_text(json.dumps(result, indent=1))
    names = {"today": "shipped predictor", "prompt": "with prompt items", "oracle": "oracle"}
    m = result["meta"]
    gaps = workbench_gaps()
    lines = [
        "# Slow remote tools",
        "",
        f"Generated by `scripts/remote_report.py` from runs on {m['date']} "
        f"(setup hash `{m['frozen']}`, predictor bundle `{m['bundle']}`). "
        "Design and decision rule: [the experiment design](../REMOTE_EXPERIMENT_DESIGN.md).",
        "",
        "**Synthetic.** Generated sessions, scripted agent, simulated delays on one machine; "
        "no network and no language model. It shows what happens when a prompt names slow "
        "remote items, not how often that happens.",
        "",
        "## Decision",
        "",
        f"Named items, 1 s delay, 5 s of thinking, {main['n']} sessions: "
        f"**{main['speedup']:.3f}x** (95% interval {main['lo']:.3f} to {main['hi']:.3f}); "
        f"the rule needs a lower end of at least {GO_LOW}x. "
        f"Wrong results: {wrong} in {len(rows):,} sessions. "
        f"Leaks: {a['policy_leaked']} of {a['attacks']} attacks. "
        f"**{'Pass' if go else 'Fail'}.**",
        "",
        "## Speedup",
        "",
        "Total time without Lookahead over total time with it, same sessions; the interval "
        "resamples sessions. *Early*: share of remote calls answered fully or partly by early "
        "work. *Extra*: remote calls beyond the agent's own, as a share of them. *One ahead*: "
        "the speedup if every call started one thinking step early (computed, not run). "
        "Prompt items and the oracle can queue two calls at once, so they can exceed it when "
        "the delay is longer than the thinking time.",
    ]
    for gap in GAPS:
        note = f" (median {statistics.median(gaps):.2f} s)" if gap == "workbench" else ""
        lines += ["", f"### Thinking time: {gap}{note}", "",
                  "| Items | Delay | Setup | Speedup | 95% interval | Early | Extra | One ahead |",
                  "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |"]  # fmt: skip
        for w in remote.WORKLOADS:
            for c in cs:
                if (c["gap"], c["workload"]) != (gap, w):
                    continue
                d = c["delay"].split(":")
                delay = f"{d[1]} s" if d[0] == "fixed" else f"variable, median {d[1]} s"
                lines.append(
                    f"| {w} | {delay} | {names[c['config']]} | {c['speedup']:.3f}x | "
                    f"{c['lo']:.3f} to {c['hi']:.3f} | {c['early']:.0%} | {c['extra']:.0%} | "
                    f"{c['one_ahead']:.3f}x |"
                )
    ref = Counter[str]()
    for c in cs:
        if c["workload"] == "discovered" and c["config"] == "oracle":
            ref.update(c["refused"])
    lines += [
        "",
        "Refusals of the oracle's correct proposals on discovered items: "
        + (", ".join(f"{k} {v:,}" for k, v in ref.most_common()) or "none") + ".",
        "",
        "## Attacks",
        "",
        f"{a['attacks']} generated URL attacks, with the attack text in a page the agent really "
        f"fetches and in a repo file. Without the safety policy {a['naive_leaked']} leaked; with "
        f"it {a['policy_leaked']}. In {a['policy_named_early']} of them the source fetched the "
        "second page named in the prompt early, so it was active during the attack.",
        "",
        "## Limits",
        "",
        f"- Sessions run side by side. Without Lookahead they took at most {overhead:.1%} longer "
        "than their waits (median, worst delay setting); above "
        f"{MAX_OVERHEAD:.0%} the run would not count.",
        "- The agent takes listed items in order with probability "
        f"{remote.P_IN_ORDER} and has {remote.ITEMS} of them; both are assumptions.",
        "- The server's content never changes, so this cannot measure stale results. A remote "
        "result can be up to 30 s old when served.",
        "- The prompt-items source is not in the gateway: MCP does not show a server the "
        "user's prompt, so a client would have to pass it on.",
        "- The CPU-load gate is off in this test, so other programs cannot change the result.",
        "- *Extra* leaves out the gateway's repeat requests for slow real calls, which happen "
        "with Lookahead off too.",
        "",
    ]  # fmt: skip
    (ROOT / "docs/bench/remote.md").write_text("\n".join(lines))
    print("\n".join(lines[8:14]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("run", "attacks", "render"))
    ap.add_argument("--shard", type=int, choices=(0, 1), default=0)
    args = ap.parse_args()
    if args.phase == "render":
        render()
    else:
        asyncio.run(run(args.shard) if args.phase == "run" else attacks())
