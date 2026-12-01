"""MCP client side of the gateway: one stdio session per upstream (PRD 10.1, 10.4).

Each upstream's process and ``ClientSession`` live in an *owner task*,
which keeps anyio's rule that a context is exited by the task that
entered it. The owner can be asked to restart the upstream, which happens
after a transport failure. Calls from any task use the live session.

A real call goes through, in order:
- the circuit breaker;
- the token bucket (real calls wait, never dropped);
- hedging after the tool's p95 latency (E0/E2 only);
- retries with restart on transport failure (idempotent calls only).

A speculative call never waits for a token and has a short timeout.

Upstream errors (``isError`` results) are returned verbatim and count as
successes for the breaker, since the server answered. The upstream
environment is the gateway's own plus the entry's ``env``, as the agent
would have launched it. Neither is ever logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from mcp.shared.session import RequestResponder

from lookahead.clock import Clock, MonotonicClock
from lookahead.engine.scheduler import TokenBucket
from lookahead.engine.types import ToolResult, digest
from lookahead.gateway.breaker import Breaker
from lookahead.gateway.config import UpstreamSpec
from lookahead.gateway.hedging import LatencyTracker, TransportError, hedged, with_retries
from lookahead.gateway.ratelimit import acquire_real

ToolsChanged = Callable[[str], Awaitable[None]]


def result_of(r: types.CallToolResult, seconds: float) -> ToolResult:
    content = r.model_dump(mode="json", by_alias=True, exclude_none=True)
    blob = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return ToolResult(content, not r.isError, digest(blob), len(blob), seconds, 0.0)


def call_result(r: ToolResult) -> types.CallToolResult:
    if isinstance(r.content, dict):
        return types.CallToolResult.model_validate(r.content)
    text = r.content if isinstance(r.content, str) else json.dumps(r.content)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)],
                                isError=not r.ok)  # fmt: skip


class SpeculationRefused(RuntimeError):
    pass


class Upstream:
    def __init__(
        self,
        spec: UpstreamSpec,
        package: str | None,
        clock: Clock,
        on_tools_changed: ToolsChanged | None = None,
        rate_per_s: float | None = None,
        start_timeout_s: float = 30.0,
    ) -> None:
        self.spec = spec
        self.name = spec.name
        self.package = package
        self.clock = clock
        self.on_tools_changed = on_tools_changed
        self.start_timeout_s = start_timeout_s
        self.session: ClientSession | None = None
        self.tools: list[types.Tool] = []
        self.breaker = Breaker(clock)
        self.bucket = (
            TokenBucket(rate_per_s, max(1.0, rate_per_s * 2), clock) if rate_per_s else None
        )
        self.latency = LatencyTracker()
        self.restarts = 0
        self.hedges = 0
        self.retries = 0
        self._ready = asyncio.Event()
        self._restart = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.error: str | None = None
        self._bg: set[asyncio.Task[None]] = set()

    # -- lifecycle -----------------------------------------------------------------

    async def _message(
        self,
        message: RequestResponder[types.ServerRequest, types.ClientResult]
        | types.ServerNotification
        | Exception,
    ) -> None:
        if isinstance(message, types.ServerNotification) and isinstance(
            message.root, types.ToolListChangedNotification
        ):
            # This runs inside the session's receive loop; a request awaited here
            # would wait for a reply that loop can never read. Refresh in a task.
            self._bg.add(t := asyncio.create_task(self._tools_changed()))
            t.add_done_callback(self._bg.discard)

    async def _tools_changed(self) -> None:
        with contextlib.suppress(Exception):
            await self._refresh_tools()
            if self.on_tools_changed is not None:
                await self.on_tools_changed(self.name)

    async def _refresh_tools(self) -> None:
        if self.session is None:
            return
        tools: list[types.Tool] = []
        cursor: str | None = None
        while True:
            res = (
                await self.session.list_tools(cursor=cursor)
                if cursor
                else await self.session.list_tools()
            )
            tools += res.tools
            cursor = res.nextCursor
            if not cursor:
                break
        self.tools = tools

    async def _wait_signal(self) -> None:
        stop = asyncio.ensure_future(self._stop.wait())
        restart = asyncio.ensure_future(self._restart.wait())
        await asyncio.wait({stop, restart}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        restart.cancel()

    async def _own(self) -> None:
        params = StdioServerParameters(
            command=self.spec.command,
            args=list(self.spec.args),
            env={**os.environ, **self.spec.env},
            cwd=self.spec.cwd,
        )
        while not self._stop.is_set():
            try:
                with open(os.devnull, "w") as errlog:  # upstream stderr is not ours to log
                    async with (
                        stdio_client(params, errlog=errlog) as (r, w),
                        ClientSession(r, w, message_handler=self._message) as session,
                    ):
                        await session.initialize()
                        self.session = session
                        await self._refresh_tools()
                        self.error = None
                        self._ready.set()
                        await self._wait_signal()
            except Exception as e:  # a crashed upstream must not take the gateway down
                self.session = None
                self.error = type(e).__name__
                self._ready.set()
                await self._wait_signal()  # retry only when asked (a call) or stop
            finally:
                self.session = None
            if self._restart.is_set():
                self._restart.clear()
                self._ready.clear()
                self.restarts += 1

    async def start(self) -> None:
        self._task = asyncio.create_task(self._own())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._ready.wait(), self.start_timeout_s)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._task, 5)

    async def restart(self) -> None:
        self._ready.clear()
        self._restart.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._ready.wait(), self.start_timeout_s)

    # -- calls ---------------------------------------------------------------------

    async def _once(
        self, tool: str, args: dict[str, Any], timeout_s: float | None
    ) -> types.CallToolResult:
        s = self.session
        if s is None:
            await self.restart()
            s = self.session
            if s is None:
                raise TransportError(f"upstream {self.name} is not running ({self.error})")
        try:
            return await s.call_tool(
                tool, args, read_timeout_seconds=timedelta(seconds=timeout_s) if timeout_s else None
            )
        except McpError as e:
            if e.error.code == types.CONNECTION_CLOSED:  # the process died under us
                await self.restart()
                raise TransportError("connection closed") from e
            raise  # a protocol-level error answer: not a transport failure
        except (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream,
                ConnectionError, OSError) as e:  # fmt: skip
            await self.restart()
            raise TransportError(str(e) or type(e).__name__) from e

    async def call(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        speculative: bool = False,
        idempotent: bool = False,
        timeout_s: float | None = None,
        rng: random.Random | None = None,
    ) -> ToolResult:
        if not self.breaker.allow():
            if speculative:
                raise SpeculationRefused(f"{self.name}: circuit open")
            return ToolResult.of(f"upstream {self.name!r} unavailable (circuit open)", ok=False)
        if self.bucket is not None:
            if speculative:
                if not self.bucket.take(real=False):
                    raise SpeculationRefused(f"{self.name}: speculative rate budget used")
            else:
                await acquire_real(self.bucket)
        t0 = time.monotonic()
        key = tool
        after = self.latency.p95(key) if idempotent and not speculative else None

        async def attempt() -> types.CallToolResult:
            res, did = await hedged(lambda: self._once(tool, args, timeout_s), after)
            if did:
                self.hedges += 1
            return res

        tries = 0

        async def counted() -> types.CallToolResult:
            nonlocal tries
            tries += 1
            return await attempt()

        try:
            r = await with_retries(counted, idempotent and not speculative, rng=rng)
        except McpError as e:
            self.breaker.success()
            dt = time.monotonic() - t0
            res = types.CallToolResult(content=[types.TextContent(type="text", text=str(e))],
                                       isError=True)  # fmt: skip
            return result_of(res, dt)
        except TransportError:
            self.breaker.failure()
            if speculative:
                raise
            return ToolResult.of(f"upstream {self.name!r} failed", ok=False)
        finally:
            self.retries += max(0, tries - 1)
        self.breaker.success()
        dt = time.monotonic() - t0
        self.latency.observe(key, dt)
        return result_of(r, dt)


class UpstreamPool:
    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or MonotonicClock()
        self.upstreams: dict[str, Upstream] = {}

    async def start(
        self,
        specs: list[tuple[UpstreamSpec, str | None]],
        on_tools_changed: ToolsChanged | None = None,
    ) -> None:
        for spec, package in specs:
            u = Upstream(spec, package, self.clock, on_tools_changed)
            self.upstreams[spec.name] = u
        await asyncio.gather(*(u.start() for u in self.upstreams.values()))

    async def stop(self) -> None:
        await asyncio.gather(*(u.stop() for u in self.upstreams.values()))
