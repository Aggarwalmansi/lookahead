"""Record and replay workbench runs (PRD 13.3, 13.5).

``record``: runs the reference agent on real LLM calls with Lookahead off
(``DirectEnv``). It saves the recording, the LTF session and a result
row. A run whose fallback chain switched model is discarded.

``replay``: runs the recording under each configuration. The prompt-hash
guard is on, so a run whose prompts differ from the recording stops with
an error and is reported as such. The configurations:

| name | engine | candidate source | gate |
| --- | --- | --- | --- |
| ``off`` | none (``DirectEnv``) | none | none |
| ``shadow`` | shadow | day-7 bundle (MIX) | EV |
| ``on`` | on | day-7 bundle (MIX) | EV |
| ``thr0.5`` | on | day-7 bundle (MIX) | p >= 0.5 |
| ``oracle`` | on | the recording's own next command | top-1 |

Each run appends one JSON row to ``<root>/results/runs.jsonl`` with:
- wall time, LLM time and tool time;
- the speculation outcome counts and engine metrics;
- whether the task was resolved, and the prompt hashes;
- the machine spec and the Lookahead commit.

Network: ``record`` calls the LLM providers named on the command line
(bench only; ADR 0024). ``replay`` makes no LLM call.

Usage::

    uv run python -m lookahead.bench.run record --tasks parse-1 --target groq:openai/gpt-oss-120b
    uv run python -m lookahead.bench.run replay --tasks parse-1 --configs off,shadow,on,oracle
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from lookahead.agent import confine
from lookahead.agent.confine import Confinement
from lookahead.agent.env import DirectEnv, engine_env
from lookahead.agent.fallback import FallbackChain, Target
from lookahead.agent.llm import (
    LLMError,
    OpenAICompatClient,
    RateLimiter,
    load_dotenv,
    load_providers,
)
from lookahead.agent.loop import Agent, AgentConfig, AgentResult
from lookahead.agent.oracle import RecordingOracle
from lookahead.agent.record_replay import (
    ModelSwitched,
    Recording,
    RecordingModel,
    ReplayMismatch,
    ReplayModel,
    TokenLatency,
)
from lookahead.bench.tasks import Lock, Task, changed_files, evaluate, load_lock, prepare, reset
from lookahead.effects.config import Mode
from lookahead.engine.types import CandidateSource
from lookahead.ltf.canonical import dumps_canonical, sha256_hex
from lookahead.ltf.io import write_sessions
from lookahead.ltf.schema import Outcome
from lookahead.paths import lookahead_home

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BUNDLE = ROOT / "data" / "models" / "8bb8d21b9143b076"


@dataclass(frozen=True)
class RunConfig:
    name: str
    mode: Mode | None  # None: no engine at all
    source: str | None  # "bundle", "oracle" or None
    gate: str = "ev"


CONFIGS: dict[str, RunConfig] = {
    c.name: c
    for c in (
        RunConfig("off", None, None),
        RunConfig("shadow", Mode.SHADOW, "bundle"),
        RunConfig("on", Mode.ON, "bundle"),
        RunConfig("thr0.5", Mode.ON, "bundle", "thr:0.5"),
        RunConfig("oracle", Mode.ON, "oracle", "top1"),
    )
}


def machine() -> dict[str, Any]:
    def git(*a: str) -> str:
        try:
            return subprocess.run(
                ["git", *a], cwd=ROOT, capture_output=True, text=True, check=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return ""

    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpus": os.cpu_count(),
        "lookahead_commit": git("rev-parse", "HEAD"),
        "lookahead_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
    }


def _confinement(root: Path, task: Task, ws: Path) -> Confinement:
    """Every agent command runs confined (ADR 0026); there is no unconfined mode."""
    if not confine.available():
        raise SystemExit("lookahead.bench.run needs macOS sandbox-exec to confine the agent")
    base = root / "agent" / task.id
    return Confinement.for_repo(ws, base / "home", base / "tmp")


def _paths(root: Path, task: Task) -> tuple[Path, Path, Path]:
    return (
        root / "recordings" / f"{task.id}.rec.jsonl",
        root / "ltf" / task.id,
        root / "results" / "runs.jsonl",
    )


def _append(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def _summary(r: AgentResult) -> dict[str, Any]:
    s = r.session
    llm = sum(
        (st.llm_call.t_end or 0) - (st.llm_call.t_request or 0) for st in s.steps if st.llm_call
    )
    tools = [tc for st in s.steps for tc in st.tool_calls]
    tool_s = sum((tc.t_end or 0) - (tc.t_start or 0) for tc in tools)
    return {
        "exit_status": r.exit_status,
        "steps": len(s.steps),
        "commands": len(tools),
        "llm_s": round(llm, 4),
        "tool_s": round(tool_s, 4),
        "outcomes": r.outcomes,
        "prompt_hashes": r.prompt_hashes,
        "prompt_hashes_sha256": sha256_hex(dumps_canonical(list(r.prompt_hashes))),
    }


def _finish(ws: Path, task: Task, r: AgentResult, ltf: Path) -> dict[str, Any]:
    files = changed_files(ws)
    ev = evaluate(ws, task)
    outcome = Outcome.RESOLVED if ev["resolved"] else Outcome.UNRESOLVED
    write_sessions(ltf, [r.session.model_copy(update={"outcome": outcome})])
    return {"evaluation": ev, "changed_files": files}


async def record_task(
    lock: Lock,
    task: Task,
    root: Path,
    targets: list[Target],
    cfg: AgentConfig,
    env: dict[str, str],
    max_tokens: int = 2048,
    retries: int = 3,
) -> dict[str, Any]:
    ws = prepare(root, task, str(lock.meta.get("python", "3.11")))
    reset(ws)
    cf = _confinement(root, task, ws)
    rec_path, ltf_dir, results = _paths(root, task)
    client = OpenAICompatClient(
        load_providers(),
        RateLimiter(lookahead_home() / "llm_usage.sqlite"),
        env=env,
        max_tokens=max_tokens,
    )
    rec = Recording(
        task.id,
        meta={
            "task_sha": sha256_hex(task.patch),
            "step_limit": cfg.step_limit,
            "max_tokens": max_tokens,
            "first_action_only": cfg.first_action_only,
        },
    )
    model = RecordingModel(FallbackChain(client, targets, retries=retries), rec)
    agent = Agent(
        model,
        DirectEnv(ws, confine=cf),
        repo_root=str(ws),
        task_id=task.id,
        repo_id=f"workbench/{task.repo.name}",
        config=cfg,
        meta={"bench": "workbench", "config": "record"},
    )
    row: dict[str, Any] = {
        "kind": "record",
        "task": task.id,
        "config": "record",
        "rep": 0,
        "machine": machine(),
        "t": time.time(),
    }
    t0 = time.monotonic()
    try:
        r = await agent.run(task.problem_statement)
    except (ModelSwitched, LLMError) as e:
        row.update(
            error=f"{type(e).__name__}: {e}",
            discarded=True,
            wall_s=round(time.monotonic() - t0, 4),
            llm_calls=len(rec.calls),
        )
        _append(results, row)
        return row
    row["wall_s"] = round(time.monotonic() - t0, 4)
    rec.save(rec_path)
    row.update(
        _summary(r),
        provider=rec.provider,
        model=rec.model,
        recording=str(rec_path.relative_to(root)),
    )
    row.update(_finish(ws, task, r, ltf_dir / "record.ltf.jsonl"))
    _append(results, row)
    return row


def _source(c: RunConfig, rec: Recording, ws: Path, bundle: Path) -> CandidateSource | None:
    if c.source == "oracle":
        return RecordingOracle(rec.actions())
    if c.source == "bundle":
        from lookahead.engine.predictor import BundleSource
        from lookahead.predict.runtime import load_bundle

        return BundleSource(load_bundle(bundle).predictor(), "mini-swe-agent", str(ws))
    return None


async def replay_task(
    lock: Lock,
    task: Task,
    root: Path,
    c: RunConfig,
    rep: int,
    bundle: Path,
    cfg: AgentConfig,
    latency: TokenLatency | None = None,
) -> dict[str, Any]:
    ws = prepare(root, task, str(lock.meta.get("python", "3.11")))
    reset(ws)
    cf = _confinement(root, task, ws)
    rec_path, ltf_dir, results = _paths(root, task)
    if not rec_path.exists():
        missing: dict[str, Any] = {
            "kind": "replay",
            "task": task.id,
            "config": c.name,
            "rep": rep,
            "t": time.time(),
            "error": f"no recording at {rec_path.relative_to(root)}",
        }
        _append(results, missing)
        return missing
    rec = Recording.load(rec_path)
    # The loop must cut replies as the recording did, or the prompts differ.
    cfg = replace(
        cfg,
        step_limit=int(rec.meta.get("step_limit", cfg.step_limit)),
        first_action_only=bool(rec.meta.get("first_action_only", False)),
    )
    row: dict[str, Any] = {
        "kind": "replay",
        "task": task.id,
        "config": c.name,
        "rep": rep,
        "machine": machine(),
        "t": time.time(),
        "provider": rec.provider,
        "model": rec.model,
        "latency_profile": "recorded" if latency is None else asdict(latency),
    }
    meta = {"bench": "workbench", "config": c.name, "rep": rep}
    t0 = time.monotonic()
    metrics: dict[str, Any] | None = None
    try:
        if c.mode is None:
            agent = Agent(
                ReplayModel(rec, latency=latency),
                DirectEnv(ws, confine=cf),
                repo_root=str(ws),
                task_id=task.id,
                repo_id=f"workbench/{task.repo.name}",
                config=cfg,
                meta=meta,
            )
            t_run = time.monotonic()
            r = await agent.run(task.problem_statement)
            run_s = time.monotonic() - t_run
        else:
            src = _source(c, rec, ws, bundle)
            async with engine_env(
                ws, c.mode, src, gate=c.gate, sandbox_dir=root / "sandboxes" / task.id, confine=cf
            ) as env:
                agent = Agent(
                    ReplayModel(rec, latency=latency),
                    env,
                    repo_root=str(ws),
                    task_id=task.id,
                    repo_id=f"workbench/{task.repo.name}",
                    config=cfg,
                    meta=meta,
                )
                t_run = time.monotonic()
                r = await agent.run(task.problem_statement)
                run_s = time.monotonic() - t_run
                metrics = env.engine.metrics.to_json()
    except ReplayMismatch as e:
        row.update(error=f"ReplayMismatch: {e}", wall_s=round(time.monotonic() - t0, 4))
        _append(results, row)
        return row
    row["wall_s"] = round(time.monotonic() - t0, 4)  # with environment set-up and teardown
    row["run_s"] = round(run_s, 4)  # the agent loop alone: what speedups compare
    row.update(_summary(r), metrics=metrics)
    row["prompts_match_recording"] = r.prompt_hashes == [x.request_hash for x in rec.calls]
    row.update(_finish(ws, task, r, ltf_dir / f"{c.name}-{rep}.ltf.jsonl"))
    _append(results, row)
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lookahead.bench.run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("record", "replay"):
        p = sub.add_parser(name)
        p.add_argument("--tasks", required=True, help="comma-separated task ids, or 'all'")
        p.add_argument("--root", type=Path, default=ROOT / "data" / "bench")
        p.add_argument("--lock", type=Path, default=None)
        p.add_argument("--step-limit", type=int, default=40)
    sub.choices["record"].add_argument(
        "--target", action="append", required=True, help="provider:model; repeat for fallbacks"
    )
    sub.choices["record"].add_argument("--env-file", type=Path, default=ROOT / ".env")
    sub.choices["record"].add_argument("--max-tokens", type=int, default=2048)
    sub.choices["record"].add_argument(
        "--first-action-only",
        action="store_true",
        help="cut each reply after its first action block (small models; ADR 0023)",
    )
    sub.choices["record"].add_argument(
        "--retries", type=int, default=3, help="retries of a 429/5xx on the same model"
    )
    rp = sub.choices["replay"]
    rp.add_argument("--configs", default="off,shadow,on,oracle")
    rp.add_argument("--reps", type=int, default=1)
    rp.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    rp.add_argument("--rep-start", type=int, default=0, help="first repetition (to resume)")
    rp.add_argument(
        "--latency",
        default="recorded",
        help="'recorded', or a linear_tokens profile JSON (ADR 0027), e.g. "
        "src/lookahead/bench/replay_latency.json",
    )
    args = ap.parse_args(argv)
    args.root = args.root.resolve()

    lock = load_lock(args.lock)
    ids = [t.id for t in lock.tasks] if args.tasks == "all" else args.tasks.split(",")
    tasks = [lock.task(i) for i in ids]
    cfg = AgentConfig(
        step_limit=args.step_limit,
        first_action_only=bool(getattr(args, "first_action_only", False)),
    )
    failed = False
    if args.cmd == "replay":
        # Repetition-major: every (task, config) gets rep 0 before any gets rep 1.
        prof = None if args.latency == "recorded" else TokenLatency.load(Path(args.latency))
        for rep in range(args.rep_start, args.reps):
            for t in tasks:
                for name in args.configs.split(","):
                    row = asyncio.run(
                        replay_task(lock, t, args.root, CONFIGS[name], rep, args.bundle, cfg, prof)
                    )
                    _report(row)
                    failed |= "error" in row or not row.get("prompts_match_recording", True)
        return 1 if failed else 0
    for t in tasks:
        if args.cmd == "record":
            env = {**os.environ, **load_dotenv(args.env_file)}
            targets = [Target.parse(s) for s in args.target]
            row = asyncio.run(
                record_task(lock, t, args.root, targets, cfg, env, args.max_tokens, args.retries)
            )
            _report(row)
            failed |= "error" in row
    return 1 if failed else 0


def _report(row: dict[str, Any]) -> None:
    keys = (
        "task",
        "config",
        "rep",
        "exit_status",
        "steps",
        "wall_s",
        "run_s",
        "llm_s",
        "tool_s",
        "outcomes",
        "error",
    )
    ev = row.get("evaluation") or {}
    out = {**{k: row[k] for k in keys if k in row}, "resolved": ev.get("resolved")}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
