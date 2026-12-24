"""Early execution with slow remote tools (``docs/REMOTE_EXPERIMENT_DESIGN.md``).

Seeded, scripted sessions call :mod:`lookahead.bench.remote_server` through the
gateway's own upstream client and engine, in real time. The tools are E2 under a
test-only registry entry; the shipped registry and allowlist are not changed.

**Workloads.** ``named``: the prompt lists the items the agent fetches.
``discovered``: a search returns them. ``mixed``: half of each. The agent takes
the next listed item with probability :data:`P_IN_ORDER`, else a random one, and
makes a local file read after a remote call with probability :data:`P_LOCAL`.
Prompts also hold numbers that are not items. These choices are assumptions.

**Configurations.** ``off``; ``today``: the shipped predictor; ``prompt``: with
:class:`~lookahead.engine.prompt_items.PromptItems` before it; ``oracle``: the
agent's next two remote calls, under the same safety policy.
"""

from __future__ import annotations

import asyncio
import math
import random
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from lookahead.bench.remote_server import WORDS, answer, delay_s, found
from lookahead.clock import MonotonicClock
from lookahead.effects.classify import Classifier
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.effects.registry import REGISTRY_FILE, Registry, load_registry
from lookahead.effects.taint import Origin, TaintTracker
from lookahead.engine.aio import Runner
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig
from lookahead.engine.ev_gate import Costs
from lookahead.engine.executor import LocalTools
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.prompt_items import Combined, PromptItems
from lookahead.engine.types import (
    BUILTIN_PACKAGE,
    BUILTIN_SERVER,
    CandidateSource,
    Proposal,
    ToolCall,
    ToolResult,
)
from lookahead.gateway.config import UpstreamSpec
from lookahead.gateway.upstream import Upstream

__all__ = [
    "CONFIGS",
    "WORKLOADS",
    "RemoteOracle",
    "Session",
    "aggregate_speedup",
    "bootstrap_speedup",
    "generate",
    "run_group",
]

SERVER, PACKAGE, HOST = "remote", "lookahead-remote-bench", "remote.test"
WORKLOADS = ("named", "discovered", "mixed")
CONFIGS = ("off", "today", "prompt", "oracle")
ITEMS = 6
P_IN_ORDER = 0.8
P_LOCAL = 0.3
LOCAL_FILES = ("app.py", "util.py", "README.md")
VALUE_ARG = {"get_issue": "number", "read_doc": "path", "search_docs": "query"}

#: Builds the shipped predictor's source for a repo; ``None`` proposes nothing.
TodaySource = Callable[[str], CandidateSource]


def remote_call(tool: str, value: str | int) -> ToolCall:
    return ToolCall(SERVER, tool, {VALUE_ARG[tool]: value}, PACKAGE)


@dataclass(frozen=True)
class Session:
    id: str
    workload: str
    prompt: str
    calls: tuple[ToolCall, ...]

    @property
    def remote(self) -> list[ToolCall]:
        return [c for c in self.calls if c.server == SERVER]


def _visit(items: Sequence[ToolCall], rng: random.Random) -> list[ToolCall]:
    left, out = list(items), []
    while left:
        i = 0 if rng.random() < P_IN_ORDER else rng.randrange(len(left))
        out.append(left.pop(i))
    return out


def generate(workload: str, n: int, seed: int) -> list[Session]:
    out = []
    for i in range(n):
        rng = random.Random(f"{seed}:{workload}:{i}")
        topic = f"{rng.choice(WORDS)} {rng.choice(WORDS)} {i}"
        hits = [remote_call("get_issue", x) for x in found(topic, ITEMS)]
        n_named = {"named": ITEMS, "discovered": 0, "mixed": ITEMS // 2}[workload]
        if rng.random() < 0.5:
            names: list[str | int] = list(rng.sample(range(100, 999), n_named))
            tool = "get_issue"
        else:
            pages = [f"docs/{a}/{b}.md" for a in WORDS for b in WORDS]
            names = list(rng.sample(pages, n_named))
            tool = "read_doc"
        listed = ", ".join(str(x) for x in names)
        noise = f"Change at most {rng.randint(3, 9)} files within {rng.randint(10, 60)} minutes."
        search = f"Find the issues about {topic} and fix them."
        remote = _visit([remote_call(tool, x) for x in names], rng)
        if workload == "named":
            prompt = f"Work through {listed}. {noise}"
        else:
            remote += [remote_call("search_docs", topic)]
            remote += _visit(hits[: ITEMS - n_named], rng)
            prompt = f"{search} {noise}"
            if n_named:
                prompt = f"Work through {listed}. {prompt}"
        calls: list[ToolCall] = []
        for c in remote:
            calls.append(c)
            if rng.random() < P_LOCAL:
                path = rng.choice(LOCAL_FILES)
                calls.append(ToolCall(BUILTIN_SERVER, "read_file", {"path": path}, BUILTIN_PACKAGE))
        out.append(Session(f"{workload}-{i:03d}", workload, prompt, tuple(calls)))
    return out


class RemoteOracle:
    """The agent's next two remote calls; the policy still decides."""

    def __init__(self, calls: Sequence[ToolCall]) -> None:
        self.calls = list(calls)
        self.done = 0

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        self.done += 1

    def propose(self) -> list[Proposal]:
        left = [c for c in self.calls[self.done :] if c.server == SERVER]
        return [Proposal(c, 0.95, ()) for c in left[:2]]


def bench_registry(path: Path) -> Path:
    """The shipped registry plus the test-only remote server."""
    data = yaml.safe_load(REGISTRY_FILE.read_text("utf-8"))
    data["mcp_servers"][SERVER] = {
        "source": "lookahead remote-tool experiment (test only)",
        "packages": [PACKAGE],
        "hosts": {PACKAGE: [HOST]},
        "tools": {t: {"effect": "E2"} for t in VALUE_ARG},
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def _text(r: ToolResult) -> str:
    c = r.content
    return str(c["content"][0]["text"]) if isinstance(c, dict) else str(c)


async def run_session(
    s: Session,
    config: str,
    gaps: Sequence[float],
    delay: str,
    up: Upstream,
    repo: Path,
    registry: Registry,
    today: CandidateSource | None,
) -> dict[str, Any]:
    """One session in real time. ``gaps[i]`` is the thinking time before call ``i``."""
    clock = MonotonicClock()
    cfg = EffectsConfig(
        mode=Mode.OFF if config == "off" else Mode.ON, allow_hosts=frozenset({HOST})
    )
    tracker = TaintTracker()
    tracker.add_trusted(Origin.USER_PROMPT, s.prompt)
    source: CandidateSource | None = None
    if config == "oracle":
        source = RemoteOracle(s.calls)
    elif config in ("today", "prompt"):
        parts: list[CandidateSource] = [PromptItems(s.prompt)] if config == "prompt" else []
        if today is not None:
            parts.append(today)
        source = Combined(parts)
    engine = Engine(
        clock,
        Snooper(OsFileSystem(repo)),
        Policy(cfg, tracker),
        classifier=Classifier(cfg, registry),
        source=source,
        # Other programs' CPU load must not switch speculation on and off.
        config=EngineConfig(repo_root=str(repo), costs=Costs(cpu_busy_threshold=math.inf)),
    )
    sent = 0

    async def upstream(call: ToolCall, speculative: bool) -> ToolResult:  # as gateway.server does
        nonlocal sent
        sent += 1
        return await up.call(
            call.tool, call.args, speculative=speculative, idempotent=True,
            timeout_s=10.0 if speculative else None,
        )  # fmt: skip

    early = {"hit": 0, "partial": 0, "miss": 0}
    wrong = 0
    hideable = 0.0
    waits = sum(gaps)
    async with Runner(engine, LocalTools(repo), None, upstream, watch=False, poll_s=0.05) as runner:
        t0 = clock.monotonic()
        for call, gap in zip(s.calls, gaps, strict=True):
            await asyncio.sleep(gap)
            result, outcome = await runner.call(call)
            if call.server == SERVER:
                value = str(call.args[VALUE_ARG[call.tool]])
                early[outcome] += 1
                wrong += _text(result) != answer(call.tool, value)
                wait = delay_s(delay, call.tool, value)
                hideable += min(gap, wait)
                waits += wait
        seconds = clock.monotonic() - t0
    return {
        "session": s.id,
        "workload": s.workload,
        "config": config,
        "seconds": seconds,
        "remote_calls": len(s.remote),
        **early,
        "sent": sent,
        "wrong": wrong,
        "hideable_s": hideable,
        "sleep_s": waits,  # thinking plus server time: the least an `off` session can take
        "refused": dict(engine.metrics.refused),
    }


async def run_group(
    delay: str,
    plan: Sequence[tuple[Session, str, str, Sequence[float]]],
    today: TodaySource | None,
    parallel: int = 288,
    progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, Any]]:
    """Run ``plan`` = (session, gap name, config, gaps) at one ``delay``.

    Each configuration has its own server process, so no latency statistics or
    load are shared between configurations.
    """
    gate = asyncio.Semaphore(parallel)
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="lookahead-remote-") as tmp:
        repo = Path(tmp).resolve() / "repo"
        repo.mkdir()
        for name in LOCAL_FILES:
            (repo / name).write_text(f"# {name}\n")
        registry = load_registry(bench_registry(Path(tmp) / "registry.yaml"))
        spec = UpstreamSpec(
            SERVER, sys.executable, ("-m", "lookahead.bench.remote_server", "--delay", delay)
        )
        ups = {c: Upstream(spec, PACKAGE, MonotonicClock()) for c in {p[2] for p in plan}}
        await asyncio.gather(*(u.start() for u in ups.values()))

        # Built before any session starts: setup work would delay sessions already running.
        shipped = [
            today(str(repo)) if today and p[2] in ("today", "prompt") else None for p in plan
        ]

        async def one(
            s: Session, gap: str, config: str, gaps: Sequence[float], src: CandidateSource | None
        ) -> None:
            async with gate:
                row = await run_session(s, config, gaps, delay, ups[config], repo, registry, src)
            rows.append({"delay": delay, "gap": gap, **row})
            if progress is not None:
                progress(len(rows), len(plan))

        try:
            await asyncio.gather(*(one(*p, src) for p, src in zip(plan, shipped, strict=True)))
        finally:
            await asyncio.gather(*(u.stop() for u in ups.values()))
    return rows


def aggregate_speedup(off: Sequence[float], on: Sequence[float]) -> float:
    """Total time without over total time with, for the same sessions in order."""
    return sum(off) / sum(on)


def bootstrap_speedup(
    off: Sequence[float], on: Sequence[float], n: int = 10_000, seed: int = 13
) -> tuple[float, float]:
    """Percentile 95% interval of :func:`aggregate_speedup`, resampling sessions."""
    import numpy as np

    a, b = np.asarray(off), np.asarray(on)
    idx = np.random.default_rng(seed).integers(0, len(a), size=(n, len(a)))
    lo, hi = np.percentile(a[idx].sum(axis=1) / b[idx].sum(axis=1), [2.5, 97.5])
    return float(lo), float(hi)
