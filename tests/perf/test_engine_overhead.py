"""Miss-path engine overhead under 1 ms p99 (day-9 acceptance; PRD 9.8).

A shorter version of ``scripts/engine_overhead.py`` (which writes the
reported numbers): real file system, this repo, 5 candidates per result.
"""

from __future__ import annotations

import random
import shutil
import time
from pathlib import Path

import pytest

from lookahead.clock import MonotonicClock
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.types import BUILTIN_PACKAGE, Proposal, ToolCall, ToolResult

ROOT = Path(__file__).resolve().parents[2]


def B(tool: str, **a: object) -> ToolCall:
    return ToolCall("lookahead", tool, dict(a), BUILTIN_PACKAGE)


@pytest.mark.perf
@pytest.mark.skipif(shutil.which("git") is None, reason="git")
def test_miss_path_p99_under_1ms() -> None:
    rng = random.Random(0)
    files = [p.relative_to(ROOT).as_posix() for p in (ROOT / "src").rglob("*.py")]

    class Src:
        def observe(self, call: ToolCall, result: ToolResult) -> None:
            pass

        def propose(self) -> list[Proposal]:
            a, b = rng.sample(files, 2)
            return [Proposal(B("read_file", path=a), 0.4), Proposal(B("read_file", path=b), 0.2),
                    Proposal(B("list_dir", path="src"), 0.1), Proposal(B("git_status"), 0.1),
                    Proposal(B("run_tests"), 0.1)]  # fmt: skip

    eng = Engine(MonotonicClock(), Snooper(OsFileSystem(ROOT)), Policy(EffectsConfig(mode=Mode.ON)),
                 source=Src(), config=EngineConfig(repo_root=str(ROOT)))  # fmt: skip
    eng.lead.observe(5.0)
    times = []
    for i in range(2200):
        call = B("read_file", path=rng.choice(files), offset=i)
        t0 = time.perf_counter()
        eng.on_call(call)
        eng.on_result(call, ToolResult.of("x" * 200, True, 0.05))
        dt = time.perf_counter() - t0
        for e in eng.ready():
            eng.fail(e.id, "bench")
        if i >= 200:
            times.append(dt)
    times.sort()
    p99 = times[int(0.99 * len(times))]
    assert p99 < 1e-3, f"miss-path p99 {p99 * 1e3:.3f} ms"
