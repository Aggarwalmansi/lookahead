"""Record workbench tasks on free hosted tiers as budget allows (day 13; ADR 0027).

Each task is recorded on **one** model (PRD 13.2). A target is tried only if
the client-side limiter's rolling 24 h window leaves room for a whole run:
``min_free_tokens`` for token-capped models, ``min_free_requests`` for
request-capped ones. A failed run is discarded, and the task is retried later
on the next target with room. When no target has room, the queue sleeps and
looks again, until every task is recorded or the deadline passes.

All calls go through ``python -m lookahead.bench.run record`` (confined
commands, the fallback chain with one target).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path.home() / ".lookahead" / "llm_usage.sqlite"


@dataclass(frozen=True)
class Target:
    spec: str  # provider:model
    max_tokens: int
    tpd: int | None = None  # daily token cap, if any
    rpd: int | None = None  # daily request cap, if any
    min_free_tokens: int = 0
    min_free_requests: int = 0


TARGETS = (
    Target("groq:openai/gpt-oss-120b", 1024, tpd=200_000, min_free_tokens=100_000),
    Target("groq:qwen/qwen3.8-27b", 1024, tpd=200_000, min_free_tokens=100_000),
    Target("openrouter:nvidia/nemotron-3-ultra-550b-a55b:free", 2048, rpd=50,
           min_free_requests=22),
    Target("gemini:gemini-3.5-flash", 2048, rpd=20, min_free_requests=20),
    Target("gemini:gemini-3.8-flash", 2048, rpd=20, min_free_requests=20),
    Target("gemini:gemini-3.7-flash", 2048, rpd=20, min_free_requests=20),
)  # fmt: skip


def used(spec: str) -> tuple[int, int]:
    """(requests, tokens) of ``spec`` in the last 24 h, from the limiter's log."""
    provider, _, model = spec.partition(":")
    if not DB.exists():
        return (0, 0)
    with sqlite3.connect(DB) as db:
        n, tok = db.execute(
            "SELECT count(*), coalesce(sum(tokens), 0) FROM calls "
            "WHERE provider = ? AND model = ? AND t > ?",
            (provider, model, time.time() - 86400),
        ).fetchone()
    return int(n), int(tok)


def has_room(t: Target) -> bool:
    n, tok = used(t.spec)
    if t.tpd is not None and t.tpd - tok < t.min_free_tokens:
        return False
    return not (t.rpd is not None and t.rpd - n < t.min_free_requests)


def recorded(root: Path) -> set[str]:
    f = root / "results" / "runs.jsonl"
    if not f.exists():
        return set()
    out = set()
    for line in f.read_text().splitlines():
        d = json.loads(line)
        if d.get("kind") == "record" and "error" not in d:
            out.add(d["task"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True, help="comma-separated, in priority order")
    ap.add_argument("--root", type=Path, default=ROOT / "data" / "bench")
    ap.add_argument("--step-limit", type=int, default=17)
    ap.add_argument("--deadline", type=float, required=True, help="unix time to stop")
    ap.add_argument("--sleep-s", type=float, default=600)
    args = ap.parse_args()
    tasks = args.tasks.split(",")
    failed_on: dict[str, set[str]] = {t: set() for t in tasks}
    while time.time() < args.deadline:
        done = recorded(args.root)
        todo = [t for t in tasks if t not in done]
        if not todo:
            print("all tasks recorded", flush=True)
            return 0
        started = False
        for task in todo:
            target = next(
                (x for x in TARGETS if x.spec not in failed_on[task] and has_room(x)), None
            )
            if target is None:
                continue
            print(f"== {time.strftime('%H:%M:%S')} {task} on {target.spec}", flush=True)
            subprocess.run(
                [sys.executable, "-m", "lookahead.bench.run", "record", "--root", str(args.root),
                 "--tasks", task, "--target", target.spec, "--step-limit", str(args.step_limit),
                 "--max-tokens", str(target.max_tokens), "--retries", "5"],
                cwd=ROOT, check=False,
            )  # fmt: skip
            if task not in recorded(args.root):
                failed_on[task].add(target.spec)
            started = True
            break  # re-read budgets and the recorded set before the next run
        if not started:
            print(f"-- {time.strftime('%H:%M:%S')} no budget; sleeping", flush=True)
            time.sleep(args.sleep_s)
    print("deadline reached", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
