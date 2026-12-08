"""Where the reference agent's bash commands run (PRD 13.1).

Every command is the built-in call ``run_command(command)``, classified by
the shell classifier (registry ``shell_arg``):

- ``DirectEnv``: runs it in the repo, with no engine. This is the
  baseline that recordings are made with.
- ``EngineEnv``: sends it through the speculation engine's ``Runner``, as
  the gateway does for its built-ins. The engine may serve a speculated
  result (``hit``/``partial``) or run the command (``miss``). E0 commands
  are speculated in place; E1 commands (test runners) run in the sandbox.

Both use the same environment variables (``agent_env``) and, when given,
the same :class:`~lookahead.agent.confine.Confinement`, so a command sees
the same world whichever path runs it. These turn off
the caches that test runs would otherwise leave in the repo (pytest's
cache provider, ``__pycache__``). A command served from the sandbox then
leaves the repo exactly as running it would have, so later listings match
(ADR 0023).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from lookahead.agent.confine import Confinement
from lookahead.clock import Clock, MonotonicClock
from lookahead.effects.classify import Classifier, ServerRef
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.aio import Runner
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig
from lookahead.engine.executor import LocalTools, split_command_result
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.sandbox import (
    Sandbox,
    content_exclude,
    git_ignored_dirs,
    git_lister,
    link_stamp_dirs,
)
from lookahead.engine.types import BUILTIN_PACKAGE, BUILTIN_SERVER, CandidateSource, ToolCall
from lookahead.ltf.schema import Effect

#: mini-swe-agent's environment defaults, plus no test caches or bytecode.
AGENT_ENV: dict[str, str] = {
    "PAGER": "cat",
    "MANPAGER": "cat",
    "LESS": "-R",
    "PIP_PROGRESS_BAR": "off",
    "TQDM_DISABLE": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTEST_ADDOPTS": "-p no:cacheprovider",
}


def agent_env(
    repo: Path, base: Mapping[str, str] | None = None, confine: Confinement | None = None
) -> dict[str, str]:
    """The command environment: ``base`` + :data:`AGENT_ENV` + the repo's
    ``.venv`` first on ``PATH`` (if it has one) + the confinement's ``HOME``
    and ``TMPDIR``."""
    env = dict(base if base is not None else os.environ)
    env.update(AGENT_ENV)
    if confine is not None:
        env.update(confine.env())
    venv = repo / ".venv"
    if (venv / "bin").is_dir():
        env["VIRTUAL_ENV"] = str(venv)
        env["PATH"] = f"{venv / 'bin'}{os.pathsep}{env.get('PATH', '')}"
    env.pop("PYTHONHOME", None)
    return env


def command_call(command: str) -> ToolCall:
    return ToolCall(BUILTIN_SERVER, "run_command", {"command": command}, BUILTIN_PACKAGE)


@dataclass(frozen=True)
class ExecResult:
    returncode: int | None  # None: timed out
    output: str
    outcome: str  # "off" (no engine), "hit", "partial", "miss"
    effect: Effect
    t_start: float
    t_end: float


class Environment(Protocol):
    async def execute(self, command: str) -> ExecResult: ...


class DirectEnv:
    def __init__(
        self,
        repo: Path,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 120.0,
        clock: Clock | None = None,
        confine: Confinement | None = None,
    ) -> None:
        self.repo = repo.resolve()
        self.tools = LocalTools(
            self.repo,
            env=env or agent_env(self.repo, confine=confine),
            command_timeout_s=timeout_s,
            command_wrapper=confine.wrap if confine is not None else None,
        )
        self.classifier = Classifier(EffectsConfig(mode=Mode.OFF))
        self.clock = clock or MonotonicClock()

    def effect(self, command: str) -> Effect:
        call = command_call(command)
        return self.classifier.mcp(
            ServerRef(call.server, call.package), call.tool, call.args
        ).effect

    async def execute(self, command: str) -> ExecResult:
        call = command_call(command)
        t0 = self.clock.monotonic()
        r = await asyncio.to_thread(self.tools.run, call)
        t1 = self.clock.monotonic()
        code, out = split_command_result(str(r.content))
        return ExecResult(code, out, "off", self.effect(command), t0, t1)


class EngineEnv:
    def __init__(self, engine: Engine, runner: Runner, clock: Clock) -> None:
        self.engine = engine
        self.runner = runner
        self.clock = clock

    async def execute(self, command: str) -> ExecResult:
        call = command_call(command)
        eff = self.engine.classify(call).effect
        t0 = self.clock.monotonic()
        r, outcome = await self.runner.call(call)
        t1 = self.clock.monotonic()
        code, out = split_command_result(str(r.content))
        return ExecResult(code, out, outcome, eff, t0, t1)


@contextlib.asynccontextmanager
async def engine_env(
    repo: Path,
    mode: Mode,
    source: CandidateSource | None,
    gate: str = "ev",
    env: Mapping[str, str] | None = None,
    timeout_s: float = 120.0,
    sandbox_dir: Path | None = None,
    clock: Clock | None = None,
    confine: Confinement | None = None,
) -> AsyncIterator[EngineEnv]:
    """An :class:`EngineEnv` on ``repo`` with a running ``Runner`` (watcher on)."""
    root = repo.resolve()
    clock = clock or MonotonicClock()
    lister = git_lister(root)
    snooper = Snooper(OsFileSystem(root), content_exclude=content_exclude(), content_lister=lister)
    engine = Engine(
        clock,
        snooper,
        Policy(EffectsConfig(mode=mode)),
        source=source,
        config=EngineConfig(
            repo_root=str(root),
            ignored_dirs=git_ignored_dirs(root),
            sandbox_links=link_stamp_dirs(root),
            gate=gate,
            timeout_s={Effect.LOCAL_READ: 10.0, Effect.HERMETIC_COMPUTE: timeout_s},
        ),
    )
    base = sandbox_dir or Path(os.environ.get("TMPDIR", "/tmp")) / f"lookahead-agent-{os.getpid()}"
    base.mkdir(parents=True, exist_ok=True)
    sandbox = Sandbox(root, base=base, lister=lister)
    tools = LocalTools(
        root,
        env=env or agent_env(root, confine=confine),
        command_timeout_s=timeout_s,
        command_wrapper=confine.wrap if confine is not None else None,
    )
    runner = Runner(engine, tools, sandbox)
    try:
        async with runner:
            yield EngineEnv(engine, runner, clock)
            await runner.idle(timeout_s=5.0)
    finally:
        sandbox.close()
