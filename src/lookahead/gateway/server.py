"""The speculative MCP gateway (PRD 10.1, 10.3, 10.6).

To the agent it is one stdio MCP server, ``lookahead``. It offers:

* Lookahead's built-in tools (``read_file``, ``list_dir``, ``search_text``,
  ``git_status``, ``git_diff``, ``git_log``, ``run_tests``), under their own
  names;
* every tool of every wrapped upstream, as ``<server>__<tool>``, with
  descriptions, input schemas and annotations passed through unchanged.

When an upstream sends ``notifications/tools/list_changed``, it is
forwarded. Resources and prompts are not proxied in v0.1.

Every ``tools/call`` goes through the engine (``engine.aio.Runner``), so
calls can be hits, partial hits or misses. Upstream errors are returned
verbatim. If the engine itself fails, the gateway **fails open**: the call
goes straight to its upstream or tool, and speculation is skipped
(fail-closed for speculation).

Nothing listens on the network. Upstream env vars and secrets are passed
through and never logged, and there is no telemetry.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.session import ServerSession
from mcp.server.stdio import stdio_server

from lookahead import __version__
from lookahead.clock import MonotonicClock
from lookahead.effects.config import EffectsConfig, load_config
from lookahead.effects.policy import Policy
from lookahead.engine.aio import Runner
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig
from lookahead.engine.executor import LocalTools
from lookahead.engine.fsview import OsFileSystem
from lookahead.engine.sandbox import (
    Sandbox,
    content_exclude,
    git_ignored_dirs,
    git_lister,
    link_stamp_dirs,
)
from lookahead.engine.types import (
    BUILTIN_PACKAGE,
    BUILTIN_SERVER,
    CandidateSource,
    ToolCall,
    ToolResult,
)
from lookahead.gateway.config import UpstreamSpec, home, load_project
from lookahead.gateway.session_log import SessionLog
from lookahead.gateway.upstream import UpstreamPool, call_result
from lookahead.ltf.schema import Effect

MAX_TOOL_NAME = 128 - len("mcp__lookahead__")
SNAPSHOT_EVERY_S = 0.5  # metrics file for `lookahead top`

_RO = types.ToolAnnotations(readOnlyHint=True, openWorldHint=False)
BUILTIN_TOOLS: list[types.Tool] = [
    types.Tool(
        name="read_file",
        description="Read a text file in the repository (optionally a line range). "
        "Results may be served from Lookahead's verified speculation cache.",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1},
            },
            "required": ["path"],
        },
        annotations=_RO,
    ),
    types.Tool(
        name="list_dir",
        description="List a directory of the repository (directories end with /).",
        inputSchema={"type": "object", "properties": {"path": {"type": "string"}}},
        annotations=_RO,
    ),
    types.Tool(
        name="search_text",
        description="Search the repository for a regular expression (ripgrep if installed); "
        "prints path:line:text, sorted by path.",
        inputSchema={
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
        },
        annotations=_RO,
    ),
    types.Tool(
        name="git_status",
        description="git status --porcelain=v1 -b of the repository.",
        inputSchema={"type": "object", "properties": {}},
        annotations=_RO,
    ),
    types.Tool(
        name="git_diff",
        description="git diff of the working tree (or the index with staged=true).",
        inputSchema={"type": "object", "properties": {"staged": {"type": "boolean"}}},
        annotations=_RO,
    ),
    types.Tool(
        name="git_log",
        description="git log --oneline of the current branch.",
        inputSchema={
            "type": "object",
            "properties": {"max_count": {"type": "integer", "minimum": 1}},
        },
        annotations=_RO,
    ),
    types.Tool(
        name="run_tests",
        description="Run the project's configured test command (or `command`) and return its "
        "output. May be served from a verified speculative run on an identical copy of the repo.",
        inputSchema={"type": "object", "properties": {"command": {"type": "string"}}},
        annotations=types.ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    ),
]


@dataclass
class GatewayOptions:
    project: Path
    upstreams: list[UpstreamSpec] | None = None  # default: from upstreams.toml
    config: EffectsConfig | None = None  # default: ~/.lookahead/config.toml + project file
    builtin: bool = True
    test_command: str = "pytest -q"
    source: CandidateSource | None = None
    bundle: Path | None = None
    session_dir: Path | None = None
    client: str = "unknown"
    extra_env: dict[str, str] = field(default_factory=dict)


@dataclass
class Route:
    server: str
    tool: str
    package: str | None


class Gateway:
    def __init__(self, opts: GatewayOptions) -> None:
        self.opts = opts
        self.project = opts.project.resolve()
        self.config = opts.config or load_config(project_dir=self.project)
        self.clock = MonotonicClock()
        self.pool = UpstreamPool(self.clock)
        self.routes: dict[str, Route] = {}
        self.tools: list[types.Tool] = []
        self.server: Server[Any, Any] = Server("lookahead", version=__version__)
        self._session: ServerSession | None = None
        self.engine: Engine | None = None
        self.runner: Runner | None = None
        self.log: SessionLog | None = None
        self.fail_open = 0
        self._sandbox: Sandbox | None = None
        #: Seconds spent in the call handler (request in -> reply out), by outcome,
        #: excluding the LTF write. Reported by `status()` as percentiles.
        self.handler_s: dict[str, list[float]] = {}
        self._snap_t = 0.0
        self._register()

    # -- tool table -------------------------------------------------------------------

    def rebuild_tools(self) -> None:
        tools: list[types.Tool] = list(BUILTIN_TOOLS) if self.opts.builtin else []
        routes: dict[str, Route] = {
            t.name: Route(BUILTIN_SERVER, t.name, BUILTIN_PACKAGE) for t in tools
        }
        for name, u in sorted(self.pool.upstreams.items()):
            for t in u.tools:
                exposed = f"{name}__{t.name}"
                if len(exposed) > MAX_TOOL_NAME or exposed in routes:
                    continue
                tools.append(t.model_copy(update={"name": exposed}))
                routes[exposed] = Route(name, t.name, u.package)
                if self.engine is not None and t.annotations is not None:
                    self.engine.annotations[(name, t.name)] = t.annotations.model_dump(
                        exclude_none=True
                    )
        self.tools, self.routes = tools, routes

    async def _tools_changed(self, _server: str) -> None:
        self.rebuild_tools()
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.send_tool_list_changed()

    # -- MCP handlers -------------------------------------------------------------------

    def _register(self) -> None:
        # The SDK's decorators are untyped.
        @self.server.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
        async def list_tools() -> list[types.Tool]:
            self._remember_session()
            return self.tools

        @self.server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
        async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
            self._remember_session()
            return await self.call(name, arguments or {})

    def _remember_session(self) -> None:
        with contextlib.suppress(LookupError):
            self._session = self.server.request_context.session

    async def _upstream(self, call: ToolCall, speculative: bool) -> ToolResult:
        u = self.pool.upstreams[call.server]
        eff = self.engine.classify(call).effect if self.engine else Effect.UNKNOWN
        idem = eff in (Effect.LOCAL_READ, Effect.NET_READ_TRUSTED)
        if speculative:
            return await u.call(
                call.tool, call.args, speculative=True, idempotent=idem, timeout_s=10.0
            )
        return await u.call(call.tool, call.args, idempotent=idem)

    async def _direct(self, call: ToolCall) -> ToolResult:
        if call.server == BUILTIN_SERVER:
            assert self.runner is not None
            return await asyncio.to_thread(self.runner.tools.run, call, None)
        return await self._upstream(call, False)

    async def call(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        route = self.routes.get(name)
        if route is None:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=f"unknown tool {name!r}")],
                isError=True,
            )
        call = ToolCall(route.server, route.tool, dict(args), route.package)
        p0 = time.perf_counter()
        t0 = time.monotonic()
        outcome = "miss"
        assert self.runner is not None
        assert self.engine is not None
        saved_before = self.engine.metrics.seconds_saved
        try:
            result, outcome = await self.runner.call(call)
        except Exception:  # fail open: never let the engine break a real call
            self.fail_open += 1
            outcome = "fail_open"
            result = await self._direct(call)
        t1 = time.monotonic()
        reply = call_result(result)
        self.handler_s.setdefault(outcome, []).append(time.perf_counter() - p0)
        if self.log is not None:
            with contextlib.suppress(Exception):  # logging must never break a call
                eff = self.engine.classify(call).effect
                saved = self.engine.metrics.seconds_saved - saved_before
                self.log.record(call, result, outcome, eff, t0, t1, saved or None)
                if t1 - self._snap_t >= SNAPSHOT_EVERY_S:
                    self._snap_t = t1
                    self.log.snapshot(self.engine.metrics, self.status())
        return reply

    def handler_ms(self) -> dict[str, dict[str, float]]:
        out = {}
        for k, xs in self.handler_s.items():
            s = sorted(xs[-20000:])
            out[k] = {
                "n": len(xs),
                "p50": round(1e3 * s[len(s) // 2], 4),
                "p99": round(1e3 * s[min(len(s) - 1, int(0.99 * len(s)))], 4),
            }
        return out

    def status(self) -> dict[str, Any]:
        return {
            "handler_ms": self.handler_ms(),
            "project": str(self.project),
            "mode": self.config.mode.value,
            "fail_open": self.fail_open,
            "upstreams": {
                n: {
                    "tools": len(u.tools),
                    "breaker": u.breaker.state.value,
                    "restarts": u.restarts,
                    "hedges": u.hedges,
                    "retries": u.retries,
                    "error": u.error,
                }
                for n, u in self.pool.upstreams.items()
            },
        }

    # -- lifecycle ----------------------------------------------------------------------

    def _make_engine(self) -> tuple[Engine, Runner, Sandbox | None]:
        root = self.project
        lister = git_lister(root)
        snooper = Snooper(
            OsFileSystem(root), content_exclude=content_exclude(), content_lister=lister
        )
        source = self.opts.source
        if source is None and self.opts.bundle is not None:
            from lookahead.engine.predictor import BundleSource
            from lookahead.predict.runtime import load_bundle

            source = BundleSource(
                load_bundle(self.opts.bundle).predictor(), self.opts.client, str(root)
            )
        engine = Engine(
            self.clock,
            snooper,
            Policy(self.config),
            source=source,
            config=EngineConfig(
                repo_root=str(root),
                ignored_dirs=git_ignored_dirs(root),
                sandbox_links=link_stamp_dirs(root),
            ),
        )
        sandbox = None
        if not sys.platform.startswith("win"):
            with contextlib.suppress(OSError):
                sandbox = Sandbox(root, base=sandbox_base(), lister=lister)
        tools = LocalTools(root, self.opts.test_command, env={**os.environ, **self.opts.extra_env})
        runner = Runner(engine, tools, sandbox, upstream=self._upstream)
        return engine, runner, sandbox

    async def serve(
        self,
        read: Any,
        write: Any,
        ready: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        specs = (
            self.opts.upstreams if self.opts.upstreams is not None else load_project(self.project)
        )
        resolved = [(s.resolved(), s.package()) for s in specs]
        self.engine, self.runner, sandbox = self._make_engine()
        self._sandbox = sandbox
        self.log = SessionLog(
            self.opts.session_dir or home() / "sessions", self.project, self.opts.client
        )
        try:
            await self.pool.start(resolved, self._tools_changed)
            self.rebuild_tools()
            async with self.runner:
                if ready is not None:
                    await ready()
                opts = self.server.create_initialization_options(
                    NotificationOptions(tools_changed=True)
                )
                await self.server.run(read, write, opts)
        finally:
            await self.pool.stop()
            if sandbox is not None:
                sandbox.close()
            self.log.snapshot(self.engine.metrics, self.status())
            self.log.close()

    async def run_stdio(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.add_signal_handler(sig, self._on_signal)
        async with stdio_server() as (read, write):
            await self.serve(read, write)

    def _on_signal(self) -> None:
        """SIGTERM/SIGINT: close the trace and remove the sandbox, then exit.

        A cancel cannot interrupt the SDK's blocking stdin read (a worker
        thread), so shutdown does its own cleanup and exits directly.
        Upstream processes see EOF on their pipes and exit.
        """
        with contextlib.suppress(Exception):
            if self.log is not None and self.engine is not None:
                self.log.snapshot(self.engine.metrics, self.status())
                self.log.close()
        with contextlib.suppress(Exception):
            if self._sandbox is not None:
                self._sandbox.close()
        os._exit(0)


def sandbox_base() -> Path:
    """This process's sandbox folder; removes folders left by dead gateways."""
    root = home() / "sandboxes"
    root.mkdir(parents=True, exist_ok=True)
    for d in root.iterdir():
        if not d.is_dir():
            continue
        pid = int(d.name) if d.name.isdigit() else None
        if pid is None or not _alive(pid):
            shutil.rmtree(d, ignore_errors=True)
    mine = root / str(os.getpid())
    mine.mkdir(exist_ok=True)
    return mine


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run(opts: GatewayOptions) -> None:
    anyio.run(Gateway(opts).run_stdio, backend="asyncio")
