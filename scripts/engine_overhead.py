"""Engine overhead on the miss and hit paths (PRD 9.8 acceptance): `make engine`.

The engine runs on this repository (real ``OsFileSystem``, real stats), in
mode ``on``, with a scripted candidate source that proposes 5 calls after
every result: reads of tracked files, a listing, a search, git status, and
a test run. Each iteration runs one real call through the engine and
times:

* ``lookup``: ``on_call`` on a miss (SRB and cache lookup, classification,
  pre-stamp of a file read-set);
* ``record``: ``on_result`` (fences, models, policy, EV gate, knapsack,
  enqueue of up to 5 candidates);
* ``miss_total``: the sum of the two, which is the engine overhead a miss
  adds (the predictor's own inference is excluded; it is measured in
  ``docs/predict/p1.md``);
* ``hit``: ``on_call`` serving a DONE speculation of a file read,
  including the commit snoop.

Speculations are drained between iterations without being timed. Tool
execution is not timed. Writes ``data/results/engine_overhead.json`` and
``docs/engine/overhead.md``.

    uv run python scripts/engine_overhead.py [--n 10000] [--seed 0]
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from lookahead.clock import MonotonicClock
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig, Outcome
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.sandbox import content_exclude, git_ignored_dirs, git_lister, link_stamp_dirs
from lookahead.engine.types import BUILTIN_PACKAGE, Proposal, ToolCall, ToolResult

ROOT = Path(__file__).resolve().parents[1]


def B(tool: str, **a: object) -> ToolCall:
    return ToolCall("lookahead", tool, dict(a), BUILTIN_PACKAGE)


class Source:
    def __init__(self, rng: random.Random, files: list[str]) -> None:
        self.rng = rng
        self.files = files

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        pass

    def propose(self) -> list[Proposal]:
        f = self.rng.sample(self.files, 2)
        return [
            Proposal(B("read_file", path=f[0]), 0.4),
            Proposal(B("read_file", path=f[1]), 0.2),
            Proposal(B("list_dir", path="src"), 0.1),
            Proposal(B("git_status"), 0.1),
            Proposal(B("run_tests"), 0.1),
        ]


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def stats(xs: list[float]) -> dict[str, float]:
    return {
        "n": len(xs),
        "p50_ms": round(pct(xs, 0.50) * 1e3, 4),
        "p99_ms": round(pct(xs, 0.99) * 1e3, 4),
        "max_ms": round(max(xs) * 1e3, 4),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10_000)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    lister = git_lister(ROOT)
    assert lister is not None, "needs a git checkout"
    files = [f for f in lister() if (ROOT / f).is_file()]
    source = Source(rng, files)
    engine = Engine(
        MonotonicClock(),
        Snooper(OsFileSystem(ROOT), content_exclude=content_exclude(), content_lister=lister),
        Policy(EffectsConfig(mode=Mode.ON)),
        source=source,
        config=EngineConfig(
            repo_root=str(ROOT),
            ignored_dirs=git_ignored_dirs(ROOT),
            sandbox_links=link_stamp_dirs(ROOT),
        ),
    )
    engine.lead.observe(5.0)
    lookup: list[float] = []
    record: list[float] = []
    total: list[float] = []
    hit: list[float] = []
    admitted = 0
    for i in range(args.n + 200):
        f = rng.choice(files)
        # A fresh offset makes every real call a true miss (no SRB entry, no cache entry).
        call = B("read_file", path=f, offset=i) if i % 3 else B("search_text", pattern=f"q{i}")
        t0 = time.perf_counter()
        lk = engine.on_call(call)
        t1 = time.perf_counter()
        res = ToolResult.of("x" * 200, True, 0.05)
        queued = engine.on_result(call, res, executed=lk.outcome is not Outcome.HIT)
        t2 = time.perf_counter()
        admitted += len(queued)
        # Drain: run the first queued read for real (to time a hit), fail the rest.
        target = None
        for e in engine.ready():
            if target is None and e.call.tool == "read_file" and engine.begin(e.id):
                content = (ROOT / e.call.args["path"]).read_text(errors="replace")
                engine.finish(e.id, ToolResult.of(content))
                target = e.call
            else:
                engine.fail(e.id, "bench")
        if target is not None:
            t3 = time.perf_counter()
            h = engine.on_call(target)
            t4 = time.perf_counter()
            engine.on_result(target, h.result or res, executed=h.outcome is not Outcome.HIT)
            for e in engine.ready():
                engine.fail(e.id, "bench")
            if i >= 200 and h.outcome is Outcome.HIT:
                hit.append(t4 - t3)
        if i >= 200 and lk.outcome is Outcome.MISS:  # first 200: warm-up
            lookup.append(t1 - t0)
            record.append(t2 - t1)
            total.append(t2 - t0)
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                            capture_output=True).stdout.decode().strip()  # fmt: skip
    res = {
        "provenance": {
            "script": "scripts/engine_overhead.py",
            "git_commit": commit,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
            "machine": f"{platform.system()} {platform.machine()}",
            "seed": args.seed,
            "repo_files": len(files),
        },
        "lookup": stats(lookup),
        "record": stats(record),
        "miss_total": stats(total),
        "hit": stats(hit),
        "candidates_admitted": admitted,
        "acceptance": {"miss_p99_under_1ms": pct(total, 0.99) < 1e-3},
    }
    out = ROOT / "data" / "results" / "engine_overhead.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=2) + "\n")
    md = ROOT / "docs" / "engine" / "overhead.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    p = res["provenance"]
    lines = [
        "# Engine overhead (day 9)",
        "",
        "Generated by `make engine` (`scripts/engine_overhead.py`); do not edit by hand. "
        f"Commit `{p['git_commit']}`, {p['machine']}, Python {p['python']}, seed {p['seed']}, "
        f"this repo ({p['repo_files']} tracked files). Real file system; tool execution and "
        "predictor inference are not included. 5 candidates are proposed after every result.",
        "",
        "| path | n | p50 ms | p99 ms | max ms |",
        "|---|---|---|---|---|",
    ]
    for k, label in (("lookup", "miss: lookup (`on_call`)"),
                     ("record", "miss: record + admit (`on_result`)"),
                     ("miss_total", "**miss total**"),
                     ("hit", "hit: lookup + commit snoop (file read)")):  # fmt: skip
        s = res[k]
        lines.append(f"| {label} | {s['n']:,} | {s['p50_ms']:.3f} | {s['p99_ms']:.3f} | "
                     f"{s['max_ms']:.3f} |")  # fmt: skip
    lines += ["", f"Miss-path p99 under 1 ms: **{res['acceptance']['miss_p99_under_1ms']}**.", ""]
    md.write_text("\n".join(lines))
    print(json.dumps({k: res[k] for k in ("lookup", "record", "miss_total", "hit")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
