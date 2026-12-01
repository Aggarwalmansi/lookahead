"""Shadow-mode replay: 50 sessions with real tools (PRD 9.8 acceptance): `make shadow`.

What is real and what is synthetic:

* **Real:** the engine, the day-7 predictor (calibrated MIX from the
  newest bundle in ``data/models``), the built-in tools (file reads,
  ``rg``, ``git``, ``pytest``), the E1 sandbox, the file watcher and the
  coherence checks.
* **Synthetic:** the agent and the repo. Each session is a seeded,
  scripted agent working on a generated Python package with tests. It
  explores (listings, reads, searches, git status), then runs
  edit -> test -> diff loops, with model "think time" between calls. Some
  steps also include external edits that bypass the agent (a user's
  editor).

The engine runs in **shadow** mode, so it speculates but never serves.
Every time a speculative result would have been served, it is compared
with the real result (for ``run_tests``, after masking durations). The
acceptance criterion is zero mismatches.

Writes ``data/results/shadow_replay.json`` and ``docs/engine/shadow.md``.

    uv run python scripts/shadow_replay.py [--sessions 50] [--steps 40] [--seed 0]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lookahead.clock import MonotonicClock
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.aio import Runner
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig
from lookahead.engine.executor import LocalTools
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.predictor import BundleSource
from lookahead.engine.sandbox import (
    Sandbox,
    content_exclude,
    git_ignored_dirs,
    git_lister,
    link_stamp_dirs,
)
from lookahead.engine.types import BUILTIN_PACKAGE, ToolCall, ToolResult
from lookahead.predict.runtime import load_bundle

ROOT = Path(__file__).resolve().parents[1]
FS_PKG = "@modelcontextprotocol/server-filesystem"
MODULES = ["ops", "parse", "fmt", "util", "stats", "cli"]


def B(tool: str, **a: object) -> ToolCall:
    return ToolCall("lookahead", tool, dict(a), BUILTIN_PACKAGE)


def make_repo(d: Path, rng: random.Random) -> None:
    (d / "calc").mkdir(parents=True)
    (d / "tests").mkdir()
    (d / "calc" / "__init__.py").write_text("")
    for i, m in enumerate(MODULES):
        k = rng.randint(1, 9)
        (d / "calc" / f"{m}.py").write_text(
            f'"""{m} helpers."""\n\nK_{m.upper()} = {k}\n\n\n'
            f"def {m}_f(x):\n    return x * K_{m.upper()} + {i}\n"
        )
        (d / "tests" / f"test_{m}.py").write_text(
            f"from calc.{m} import K_{m.upper()}, {m}_f\n\n\n"
            f"def test_{m}():\n    assert {m}_f(1) == K_{m.upper()} + {i}\n"
        )
    (d / "README.md").write_text("# calc\n\nSee calc/ops.py and tests/test_ops.py.\n")
    (d / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], cwd=d, env=env, check=True, capture_output=True)  # fmt: skip
    old = time.time() - 5
    for p in d.rglob("*"):
        if ".git" not in p.parts:
            os.utime(p, (old, old))


def plan(rng: random.Random, steps: int) -> list[tuple[str, Any]]:
    """A scripted session: explore, then edit -> test loops."""
    out: list[tuple[str, Any]] = [("call", B("list_dir", path=".")),
                                  ("call", B("read_file", path="README.md")),
                                  ("call", B("git_status"))]  # fmt: skip
    while len(out) < steps:
        m = rng.choice(MODULES)
        src, test = f"calc/{m}.py", f"tests/test_{m}.py"
        loop: list[tuple[str, Any]] = []
        if rng.random() < 0.5:
            loop.append(("call", B("search_text", pattern=f"K_{m.upper()}", path=".")))
        loop += [("call", B("read_file", path=src)), ("call", B("read_file", path=test))]
        if rng.random() < 0.2:
            loop.append(("call", B("list_dir", path="calc")))
        for _ in range(rng.randint(1, 3)):
            loop += [("edit", (src, m)), ("call", B("run_tests")), ("call", B("git_diff"))]
            if rng.random() < 0.5:
                loop.append(("call", B("read_file", path=src)))
        loop.append(("call", B("git_status")))
        if rng.random() < 0.3:
            loop.append(("external", rng.choice(MODULES)))
        out += loop
    return out[:steps]


async def session(i: int, args: argparse.Namespace, bundle: Any) -> dict[str, Any]:
    rng = random.Random(args.seed * 1000 + i)
    tmp = Path(tempfile.mkdtemp(prefix="lookahead-replay-"))
    repo = tmp / "repo"
    make_repo(repo, rng)
    lister = git_lister(repo)
    source = BundleSource(bundle.predictor(model="MIX"), "claude-code", str(repo))
    engine = Engine(
        MonotonicClock(),
        Snooper(OsFileSystem(repo), content_exclude=content_exclude(), content_lister=lister),
        Policy(EffectsConfig(mode=Mode.SHADOW)),
        source=source,
        config=EngineConfig(
            repo_root=str(repo),
            ignored_dirs=git_ignored_dirs(repo),
            sandbox_links=link_stamp_dirs(repo),
        ),
    )
    tools = LocalTools(repo, test_command=f"{sys.executable} -m pytest -q -p no:randomly")
    sandbox = Sandbox(repo, base=tmp, lister=lister)

    async def upstream(call: ToolCall, speculative: bool) -> ToolResult:  # the fs server's write
        p = repo / call.args["path"]
        p.write_text(call.args["content"])
        return ToolResult.of("ok")

    outcomes: Counter[str] = Counter()
    try:
        async with Runner(engine, tools, sandbox, upstream=upstream, poll_s=0.01) as runner:
            for kind, x in plan(rng, args.steps):
                if kind == "call":
                    _, outcome = await runner.call(x)
                    outcomes[outcome] += 1
                elif kind == "edit":
                    path, m = x
                    body = (repo / path).read_text()
                    k = rng.randint(1, 9)
                    new = (
                        "\n".join(
                            f"K_{m.upper()} = {k}" if ln.startswith(f"K_{m.upper()} =") else ln
                            for ln in body.splitlines()
                        )
                        + "\n"
                    )
                    if rng.random() < 0.2:  # sometimes the edit breaks the test
                        new = new.replace("return x *", "return 1 + x *")
                    call = ToolCall("fs", "edit_file", {"path": path, "content": new}, FS_PKG)
                    await runner.call(call)
                else:  # an external edit by the user's editor, not through the agent
                    p = repo / "calc" / f"{x}.py"
                    p.write_text(p.read_text() + f"# touched {rng.random():.3f}\n")
                await asyncio.sleep(rng.uniform(args.think_min, args.think_max))
            await runner.idle(timeout_s=30)
    finally:
        sandbox.close()
        shutil.rmtree(tmp, ignore_errors=True)
    m = engine.metrics.to_json()
    m["outcomes"] = dict(outcomes)
    m["dropped_candidates"] = source.dropped
    return m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", type=int, default=50)
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--think-min", type=float, default=0.1)
    ap.add_argument("--think-max", type=float, default=0.6)
    ap.add_argument("--bundle", type=Path, default=None)
    args = ap.parse_args()
    models = ROOT / "data" / "models"
    bpath = args.bundle or max(models.iterdir(), key=lambda p: p.stat().st_mtime)
    bundle = load_bundle(bpath)
    t0 = time.time()
    per: list[dict[str, Any]] = []
    for i in range(args.sessions):
        r = asyncio.run(session(i, args, bundle))
        per.append(r)
        print(
            f"session {i + 1}/{args.sessions}: compared {r['shadow_compared']}, "
            f"mismatches {r['shadow_mismatches']}, issued {r['speculations_issued']}"
        )
    keys = ["real_calls", "eligible_calls", "speculations_issued", "speculations_started",
            "speculations_done", "useful", "shadow_would_hit", "shadow_would_partial",
            "shadow_compared", "shadow_mismatches", "cpu_seconds_wasted"]  # fmt: skip
    total: dict[str, Any] = {k: sum(r[k] for r in per) for k in keys}
    for k in ("squashes", "refused", "shadow_by_tool", "shadow_mismatch_by_tool"):
        c: Counter[str] = Counter()
        for r in per:
            c.update(r[k])
        total[k] = dict(sorted(c.items()))
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                            capture_output=True).stdout.decode().strip()  # fmt: skip
    res = {
        "provenance": {
            "script": "scripts/shadow_replay.py",
            "git_commit": commit,
            "bundle": bpath.name,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
            "machine": f"{platform.system()} {platform.machine()}",
            "seed": args.seed,
            "sessions": args.sessions,
            "steps": args.steps,
            "think_s": [args.think_min, args.think_max],
            "wall_s": round(time.time() - t0, 1),
        },
        "total": total,
        "sessions": per,
        "acceptance": {"zero_shadow_mismatches": total["shadow_mismatches"] == 0},
    }
    out = ROOT / "data" / "results" / "shadow_replay.json"
    out.write_text(json.dumps(res, indent=2) + "\n")
    p, t = res["provenance"], total
    lines = [
        "# Shadow-mode replay (day 9)",
        "",
        "Generated by `make shadow` (`scripts/shadow_replay.py`); do not edit by hand. "
        f"Commit `{p['git_commit']}`, predictor bundle `{p['bundle']}` (calibrated MIX), "
        f"{p['machine']}, seed {p['seed']}, {p['wall_s']} s.",
        "",
        f"{p['sessions']} scripted sessions of {p['steps']} steps on a generated Python package "
        "(the agent and repo are synthetic; the engine, predictor, tools, sandbox, watcher and "
        f"coherence checks are real). Think time {p['think_s'][0]} to {p['think_s'][1]} s "
        "per step.",
        "",
        "| metric | value |",
        "|---|---|",
    ]
    for k in keys:
        v = t[k]
        lines.append(f"| {k} | {v:,.2f} |" if isinstance(v, float) else f"| {k} | {v:,} |")
    lines += ["", "Shadow comparisons by tool (mismatches):", ""]
    for tool, n in t["shadow_by_tool"].items():
        lines.append(f"- `{tool}`: {n:,} ({t['shadow_mismatch_by_tool'].get(tool, 0)})")
    squashes = ", ".join(f"{k} {v:,}" for k, v in t["squashes"].items())
    ok = res["acceptance"]["zero_shadow_mismatches"]
    lines += ["", f"Squashes by reason: {squashes}.", "", f"Zero shadow mismatches: **{ok}**.", ""]
    (ROOT / "docs" / "engine").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "engine" / "shadow.md").write_text("\n".join(lines))
    print(json.dumps({k: total[k] for k in keys}, indent=1))
    return 0 if total["shadow_mismatches"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
