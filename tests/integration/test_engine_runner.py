"""The engine with real execution: files, git, a sandbox and the watcher (PRD 9).

A temporary git repo with a tiny Python package and a test. A scripted
predictor proposes the next calls; the agent's real calls, edits and
external edits interleave. Every served result must equal what running the
call for real returns at that moment.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lookahead.clock import MonotonicClock
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.aio import Runner
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig
from lookahead.engine.executor import LocalTools, normalize_test_output
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.sandbox import Sandbox, content_exclude, git_lister
from lookahead.engine.types import BUILTIN_PACKAGE, Proposal, ToolCall, ToolResult

pytestmark = pytest.mark.skipif(
    sys.platform.startswith("win") or not shutil.which("git"), reason="needs git and POSIX"
)


def B(tool: str, **args: object) -> ToolCall:
    return ToolCall("lookahead", tool, dict(args), BUILTIN_PACKAGE)


class Script:
    def __init__(self) -> None:
        self.next: list[Proposal] = []

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        pass

    def propose(self) -> list[Proposal]:
        out, self.next = self.next, []
        return out


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    (r / "pkg" / "__init__.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "test_pkg.py").write_text(
        "from pkg import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n"
    )
    (r / "README.md").write_text("hello world\n")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], cwd=r, env=env, check=True, capture_output=True)  # fmt: skip
    old = time.time() - 10  # files are not "racy" at the start
    for p in r.rglob("*"):
        if ".git" not in p.parts:
            os.utime(p, (old, old))
    return r


def make(repo: Path, mode: Mode) -> tuple[Runner, Script, LocalTools]:
    lister = git_lister(repo)
    fs = OsFileSystem(repo)
    snooper = Snooper(fs, content_exclude=content_exclude(), content_lister=lister)
    script = Script()
    engine = Engine(
        MonotonicClock(), snooper, Policy(EffectsConfig(mode=mode)), source=script,
        config=EngineConfig(repo_root=str(repo)),
    )  # fmt: skip
    engine.lead.observe(30.0)
    tools = LocalTools(
        repo, test_command=f"{sys.executable} -m pytest -q -p no:randomly -p no:cacheprovider"
    )
    sandbox = Sandbox(repo, lister=lister)
    return Runner(engine, tools, sandbox, watch=True, poll_s=0.01), script, tools


async def check(runner: Runner, tools: LocalTools, call: ToolCall) -> str:
    want = tools.run(call)
    got, outcome = await runner.call(call)
    if call.tool == "run_tests":
        assert normalize_test_output(got.content) == normalize_test_output(want.content)
    else:
        assert got.content == want.content, (call, outcome)
    assert got.ok == want.ok
    return outcome


def test_hits_and_invalidation(repo: Path) -> None:
    async def main() -> None:
        runner, script, tools = make(repo, Mode.ON)
        async with runner:
            script.next = [
                Proposal(B("read_file", path="pkg/__init__.py"), 0.9),
                Proposal(B("run_tests"), 0.9),
            ]
            assert await check(runner, tools, B("list_dir", path=".")) == "miss"
            await runner.idle()
            assert await check(runner, tools, B("read_file", path="pkg/__init__.py")) == "hit"
            assert await check(runner, tools, B("run_tests")) == "hit"
            # External edit: the next speculation of the same read must not be stale.
            script.next = [Proposal(B("read_file", path="README.md"), 0.9),
                           Proposal(B("run_tests"), 0.9)]  # fmt: skip
            await check(runner, tools, B("git_status"))
            await runner.idle()
            (repo / "README.md").write_text("changed!!!\n")
            (repo / "pkg" / "__init__.py").write_text("def add(a, b):\n    return a - b\n")
            assert await check(runner, tools, B("read_file", path="README.md")) == "miss"
            assert await check(runner, tools, B("run_tests")) == "miss"  # now failing
            m = runner.engine.metrics
            assert m.hits >= 2
            assert m.shadow_mismatches == 0
        runner.sandbox.close() if runner.sandbox else None

    asyncio.run(main())


def test_shadow_mode_matches_real(repo: Path) -> None:
    async def main() -> None:
        runner, script, tools = make(repo, Mode.SHADOW)
        async with runner:
            for _ in range(3):
                script.next = [Proposal(B("read_file", path="README.md"), 0.9),
                               Proposal(B("git_status"), 0.8),
                               Proposal(B("run_tests"), 0.9)]  # fmt: skip
                await check(runner, tools, B("list_dir", path="."))
                await runner.idle()
                for c in (B("read_file", path="README.md"), B("git_status"), B("run_tests")):
                    assert await check(runner, tools, c) == "miss"  # shadow never serves
            m = runner.engine.metrics
            assert m.shadow_compared >= 3
            assert m.shadow_mismatches == 0
        runner.sandbox.close() if runner.sandbox else None

    asyncio.run(main())
