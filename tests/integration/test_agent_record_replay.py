"""Reference agent + record/replay on a toy repo (PRD 13.1, 13.3; day 12).

A scripted model stands in for the LLM. The run is recorded with
speculation off, then replayed with the engine off, in shadow mode, and on
with the oracle source. Every replay must send byte-identical prompts
(same hash per step), which is the day-12 acceptance criterion in
miniature.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from lookahead.agent import confine as confine_mod
from lookahead.agent.confine import Confinement
from lookahead.agent.env import DirectEnv, agent_env, engine_env
from lookahead.agent.llm import Completion, Message
from lookahead.agent.loop import Agent
from lookahead.agent.oracle import RecordingOracle
from lookahead.agent.prompts import ACTION_FENCE, SUBMIT_SENTINEL
from lookahead.agent.record_replay import (
    Recording,
    RecordingModel,
    ReplayMismatch,
    ReplayModel,
)
from lookahead.effects.config import Mode
from lookahead.ltf.schema import SpecOutcome

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX shell")

FIX = "printf 'def add(a, b):\\n    return a + b\\n' > mod.py"
SCRIPT = [
    "ls -la",
    "cat mod.py",
    "python -m pytest -q test_mod.py",
    FIX,
    "python -m pytest -q test_mod.py",
    "cat mod.py",
    f"echo {SUBMIT_SENTINEL}",
]
UNAME = ("Linux", "6.0", "x86_64")


def reply(cmd: str) -> str:
    return f"THOUGHT: next.\n\n```{ACTION_FENCE}\n{cmd}\n```"


class ScriptedChain:
    """Stands in for FallbackChain: answers from a script, one model."""

    def __init__(self, replies: Sequence[str], latency_s: float = 0.4) -> None:
        self.replies = list(replies)
        self.i = 0
        self.latency_s = latency_s

    async def complete(self, messages: Sequence[Message]) -> Completion:
        text = self.replies[self.i]
        self.i += 1
        await asyncio.sleep(0)
        return Completion(text, "fake", "fake-model", "stop", 100, 20, 0, self.latency_s)


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "w" / "repo"  # alone in its parent: `ls -la` shows `..`
    r.mkdir(parents=True)
    (r / "mod.py").write_text("def add(a, b):\n    return a - b\n")
    (r / "test_mod.py").write_text(
        "from mod import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    git(r, "init", "-q")
    git(r, "add", ".")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed")
    return r


def reset(repo: Path) -> None:
    git(repo, "checkout", "-q", "--", ".")
    git(repo, "clean", "-qfdx")


def agent(model: object, env: object, repo: Path) -> Agent:
    return Agent(model, env, repo_root=str(repo), task_id="toy", repo_id="toy",  # type: ignore[arg-type]
                 uname=UNAME)  # fmt: skip


def test_record_then_replay_gives_identical_prompts(repo: Path, tmp_path: Path) -> None:
    async def main() -> None:
        rec = Recording("toy")
        chain = ScriptedChain([reply(c) for c in SCRIPT])
        base = await agent(RecordingModel(chain, rec), DirectEnv(repo), repo).run("fix add")  # type: ignore[arg-type]
        assert base.exit_status == "Submitted"
        assert len(rec.calls) == len(SCRIPT)
        assert rec.actions() == SCRIPT
        path = tmp_path / "toy.rec.jsonl"
        rec.save(path)
        rec = Recording.load(path)
        assert [c.request_hash for c in rec.calls] == base.prompt_hashes
        # The recorded session is valid LTF with exact timing.
        s = base.session
        assert s.timing_quality.value == "exact"
        assert len(s.steps) == len(SCRIPT)
        assert all(st.llm_call and st.llm_call.prompt_segments for st in s.steps)
        assert s.steps[2].tool_calls[0].tool.value == "run_tests"

        for mode, oracle in ((Mode.OFF, False), (Mode.SHADOW, True), (Mode.ON, True)):
            reset(repo)
            src = RecordingOracle(rec.actions()) if oracle else None
            gate = "top1" if oracle else "ev"
            async with engine_env(repo, mode, src, gate=gate, sandbox_dir=tmp_path / "sbx") as env:
                r = await agent(ReplayModel(rec), env, repo).run("fix add")
                if mode is Mode.ON:
                    m = env.engine.metrics.to_json()
            assert r.exit_status == "Submitted", mode
            assert r.prompt_hashes == base.prompt_hashes, mode
            assert (repo / "mod.py").read_text().endswith("a + b\n")
        # With the oracle on, at least one command was served speculatively.
        served = [
            tc.spec.outcome
            for st in r.session.steps
            for tc in st.tool_calls
            if tc.spec is not None and tc.spec.outcome in (SpecOutcome.HIT, SpecOutcome.PARTIAL)
        ]
        assert served, m

    asyncio.run(main())


def test_replay_guard_fails_loudly_on_a_changed_prompt(repo: Path) -> None:
    async def main() -> None:
        rec = Recording("toy")
        chain = ScriptedChain([reply(c) for c in SCRIPT])
        await agent(RecordingModel(chain, rec), DirectEnv(repo), repo).run("fix add")  # type: ignore[arg-type]
        reset(repo)
        (repo / "mod.py").write_text("def add(a, b):\n    return a * b\n")  # a different world
        with pytest.raises(ReplayMismatch, match="step 2"):
            await agent(ReplayModel(rec), DirectEnv(repo), repo).run("fix add")

    asyncio.run(main())


def test_agent_env_disables_test_caches(repo: Path) -> None:
    env = agent_env(repo, {"PATH": "/usr/bin"})
    assert env["PYTEST_ADDOPTS"] == "-p no:cacheprovider"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    (repo / ".venv" / "bin").mkdir(parents=True)
    env = agent_env(repo, {"PATH": "/usr/bin"})
    assert env["PATH"].startswith(str(repo / ".venv" / "bin"))


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_confined_commands_cannot_leave_the_repo(repo: Path, tmp_path: Path) -> None:
    """Day 12: an unconfined model run listed the owner's home folder (ADR 0026)."""
    secret = tmp_path / "w" / "secret.txt"  # next to the repo, outside it
    secret.write_text("TOP-SECRET-7731\n")
    cf = Confinement.for_repo(repo, tmp_path / "agent" / "home", tmp_path / "agent" / "tmp")

    async def main() -> None:
        env = DirectEnv(repo, confine=cf)
        r = await env.execute(f"cat {secret}")
        assert r.returncode != 0
        assert "Operation not permitted" in r.output
        assert "TOP-SECRET-7731" not in r.output
        r = await env.execute(f"ls {Path.home()}")
        assert "Operation not permitted" in r.output
        r = await env.execute(f"echo x > {tmp_path / 'w' / 'out.txt'}")
        assert r.returncode != 0
        assert not (tmp_path / "w" / "out.txt").exists()
        net = "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\""
        assert (await env.execute(net)).returncode != 0
        r = await env.execute("cat mod.py && python -m pytest -q test_mod.py")
        assert "def add" in r.output
        assert "1 failed" in r.output  # the tests still run inside the repo
        r = await env.execute("echo $HOME && touch $TMPDIR/ok && ls $TMPDIR")
        assert str(cf.home) in r.output
        assert "ok" in r.output

    asyncio.run(main())


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_confined_python_random_is_seeded(repo: Path, tmp_path: Path) -> None:
    """Day 12: an unseeded ``random.choices`` script broke a replay at step 13."""
    cf = Confinement.for_repo(repo, tmp_path / "agent" / "home", tmp_path / "agent" / "tmp")
    cmd = "python -c 'import random; print(random.choices(range(20), k=8))'"

    async def main() -> list[str]:
        env = DirectEnv(repo, confine=cf)
        return [(await env.execute(cmd)).output for _ in range(2)]

    a, b = asyncio.run(main())
    assert a == b
    assert a.startswith("[")


@pytest.mark.skipif(not confine_mod.available(), reason="macOS sandbox-exec")
def test_confined_record_and_speculative_replay_match(repo: Path, tmp_path: Path) -> None:
    cf = Confinement.for_repo(repo, tmp_path / "agent" / "home", tmp_path / "agent" / "tmp")

    async def main() -> None:
        rec = Recording("toy")
        chain = ScriptedChain([reply(c) for c in SCRIPT])
        base = await agent(RecordingModel(chain, rec), DirectEnv(repo, confine=cf), repo).run("x")  # type: ignore[arg-type]
        assert base.exit_status == "Submitted"
        reset(repo)
        src = RecordingOracle(rec.actions())
        async with engine_env(repo, Mode.ON, src, gate="top1", sandbox_dir=tmp_path / "sbx",
                              confine=cf) as env:  # fmt: skip
            r = await agent(ReplayModel(rec), env, repo).run("x")
        assert r.prompt_hashes == base.prompt_hashes
        assert r.outcomes.get("hit", 0) + r.outcomes.get("partial", 0) > 0

    asyncio.run(main())


def test_new_command_forms_hit_and_symlinked_cd_is_refused(tmp_path: Path) -> None:
    """ADR 0033 end to end: equal output from a speculated run; no cd through a link."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "test_a.py").write_text(
        "import unittest\n\n\nclass T(unittest.TestCase):\n"
        "    def test_a(self) -> None:\n        self.assertTrue(True)\n"
    )
    (repo / "link").symlink_to(repo / "pkg", target_is_directory=True)
    old = time.time() - 60
    os.utime(repo / "pkg" / "test_a.py", (old, old))
    test = "python -m unittest 2>&1 | tail -1"

    async def main() -> None:
        cmds = ["ls", f"cd pkg && {test}", f"cd link && {test}"]
        src = RecordingOracle(cmds)
        async with engine_env(repo, Mode.ON, src, gate="top1", sandbox_dir=tmp_path / "sbx") as env:
            await env.execute(cmds[0])
            await env.runner.idle()
            hit = await env.execute(cmds[1])
            assert (hit.outcome, hit.returncode, hit.output) == ("hit", 0, "OK\n")
            await env.runner.idle()
            assert (await env.execute(cmds[2])).outcome == "miss"
            assert env.engine.metrics.refused["cwd"] == 1

    asyncio.run(main())


@pytest.mark.parametrize("when", ["before", "after"])
def test_no_wrong_result_when_tests_need_an_ignored_file(tmp_path: Path, when: str) -> None:
    """CORRECTIONS 71: the sandbox lacks ``gen.py``, so its failing run must not be served."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("gen.py\n")
    (repo / "test_a.py").write_text("import unittest\nimport gen\n")
    old = time.time() - 60
    for f in repo.glob("*"):
        os.utime(f, (old, old))
    test = "python -m unittest 2>&1 | tail -1"

    async def main() -> None:
        src = RecordingOracle(["ls", test])
        async with engine_env(repo, Mode.ON, src, gate="top1", sandbox_dir=tmp_path / "sbx") as env:
            if when == "before":
                (repo / "gen.py").write_text("")
            await env.execute("ls")
            await env.runner.idle()
            (repo / "gen.py").write_text("")
            r = await env.execute(test)
            assert r.outcome == "miss"
            assert "FAILED" not in r.output
            if when == "before":
                assert env.engine.metrics.squashes["uncopied"] == 1
            else:
                assert env.engine.metrics.speculations_done >= 1

    asyncio.run(main())
