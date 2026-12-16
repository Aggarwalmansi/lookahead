"""MCP client side of the gateway: one stdio session per upstream (PRD 10.1, 10.4).

Protocol (ADR 0032): the client is the SDK's dual-era ``Client`` in ``auto``
mode. It probes ``server/discover`` and speaks 2026-07-28 statelessly to a
modern upstream, and falls back to the ``initialize`` handshake for a legacy
one. Health is judged by request-level failures only; nothing pings.
Tool-list changes arrive as ``notifications/tools/list_changed`` from a
legacy upstream, or on a ``subscriptions/listen`` stream from a modern one.

Multi round-trip requests (2026-07-28): an upstream may answer
``tools/call`` with an ``input_required`` result. It is passed back to the
agent unchanged, and the agent's retry (``inputResponses``/``requestState``)
goes straight to the upstream. A speculative call that gets
``input_required`` is refused: speculation never asks for input.

Each upstream's process and client session live in an *owner task*,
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
from dataclasses import dataclass
from typing import Any

import anyio
from mcp import Client, StdioServerParameters, types
from mcp.client.session import IncomingMessage
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from lookahead import __version__
from lookahead.clock import Clock, MonotonicClock
from lookahead.engine.scheduler import TokenBucket
from lookahead.engine.types import ToolResult, digest
from lookahead.gateway.breaker import Breaker
from lookahead.gateway.config import UpstreamSpec
from lookahead.gateway.hedging import LatencyTracker, TransportError, hedged, with_retries
from lookahead.gateway.ratelimit import acquire_real

ToolsChanged = Callable[[str], Awaitable[None]]
UpstreamResult = types.CallToolResult | types.InputRequiredResult

#: The upstream's own identity stamp (2026-07-28 ``_meta``). The agent talks to
#: the gateway, which stamps its own; the upstream's is dropped on the way back.
SERVER_INFO_META = "io.modelcontextprotocol/serverInfo"
INPUT_REQUIRED = "input_required"


def _dump(r: UpstreamResult) -> dict[str, Any]:
    content = r.model_dump(mode="json", by_alias=True, exclude_none=True)
    meta = content.get("_meta")
    if isinstance(meta, dict) and SERVER_INFO_META in meta:
        meta = {k: v for k, v in meta.items() if k != SERVER_INFO_META}
        if meta:
            content["_meta"] = meta
        else:
            del content["_meta"]
    return content


def is_input_required(content: object) -> bool:
    return isinstance(content, dict) and content.get("resultType") == INPUT_REQUIRED


def result_of(r: UpstreamResult, seconds: float) -> ToolResult:
    content = _dump(r)
    blob = json.dumps(content, sort_keys=True, separators=(",", ":"))
    ok = isinstance(r, types.CallToolResult) and not r.is_error
    return ToolResult(content, ok, digest(blob), len(blob), seconds, 0.0)


def call_result(r: ToolResult) -> UpstreamResult:
    if is_input_required(r.content):
        return types.InputRequiredResult.model_validate(r.content)
    if isinstance(r.content, dict):
        return types.CallToolResult.model_validate(r.content)
    text = r.content if isinstance(r.content, str) else json.dumps(r.content)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)],
                                is_error=not r.ok)  # fmt: skip


class SpeculationRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class Continuation:
    """The agent's retry of an ``input_required`` call (2026-07-28 MRTR)."""

    input_responses: types.InputResponses | None = None
    request_state: str | None = None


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
        self.client: Client | None = None
        self.protocol_version: str | None = None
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

    async def _message(self, message: IncomingMessage) -> None:
        if isinstance(message, types.ToolListChangedNotification):
            # This runs inside the session's receive loop; a request awaited here
            # would wait for a reply that loop can never read. Refresh in a task.
            self._spawn_tools_changed()

    def _spawn_tools_changed(self) -> None:
        self._bg.add(t := asyncio.create_task(self._tools_changed()))
        t.add_done_callback(self._bg.discard)

    async def _listen(self, client: Client) -> None:
        """2026-07-28: tool-list changes arrive on a ``subscriptions/listen`` stream."""
        with contextlib.suppress(Exception):  # no listen support: no change events
            async with client.listen(tools_list_changed=True) as sub:
                async for _event in sub:
                    self._spawn_tools_changed()

    async def _tools_changed(self) -> None:
        with contextlib.suppress(Exception):
            await self._refresh_tools()
            if self.on_tools_changed is not None:
                await self.on_tools_changed(self.name)

    async def _refresh_tools(self) -> None:
        if self.client is None:
            return
        tools: list[types.Tool] = []
        cursor: str | None = None
        while True:
            res = await self.client.list_tools(cursor=cursor)
            tools += res.tools
            cursor = res.next_cursor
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
                        Client(
                            stdio_client(params, errlog=errlog),
                            mode="auto",  # probe server/discover, else the handshake
                            cache=None,  # the gateway relays; it never answers from a cache
                            message_handler=self._message,
                            client_info=types.Implementation(name="lookahead", version=__version__),
                        ) as client,
                        anyio.create_task_group() as tg,
                    ):
                        self.client = client
                        self.protocol_version = client.protocol_version
                        await self._refresh_tools()
                        if client.protocol_version in MODERN_PROTOCOL_VERSIONS:
                            tg.start_soon(self._listen, client)
                        self.error = None
                        self._ready.set()
                        await self._wait_signal()
                        tg.cancel_scope.cancel()
            except Exception as e:  # a crashed upstream must not take the gateway down
                self.client = None
                self.error = type(e).__name__
                self._ready.set()
                await self._wait_signal()  # retry only when asked (a call) or stop
            finally:
                self.client = None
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
        self,
        tool: str,
        args: dict[str, Any],
        timeout_s: float | None,
        cont: Continuation | None = None,
    ) -> UpstreamResult:
        c = self.client
        if c is None:
            await self.restart()
            c = self.client
            if c is None:
                raise TransportError(f"upstream {self.name} is not running ({self.error})")
        try:
            # The session call, not Client.call_tool: an input_required result is
            # relayed to the agent, never answered by the gateway.
            return await c.session.call_tool(
                tool,
                args,
                read_timeout_seconds=timeout_s,
                input_responses=cont.input_responses if cont else None,
                request_state=cont.request_state if cont else None,
                allow_input_required=True,
            )
        except MCPError as e:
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
        cont: Continuation | None = None,
    ) -> ToolResult:
        if speculative and cont is not None:
            raise SpeculationRefused(f"{self.name}: a multi round-trip retry is never speculated")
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

        async def attempt() -> UpstreamResult:
            res, did = await hedged(lambda: self._once(tool, args, timeout_s, cont), after)
            if did:
                self.hedges += 1
            return res

        tries = 0

        async def counted() -> UpstreamResult:
            nonlocal tries
            tries += 1
            return await attempt()

        try:
            r = await with_retries(counted, idempotent and not speculative, rng=rng)
        except MCPError as e:
            self.breaker.success()
            dt = time.monotonic() - t0
            res = types.CallToolResult(content=[types.TextContent(type="text", text=str(e))],
                                       is_error=True)  # fmt: skip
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
        if isinstance(r, types.InputRequiredResult):
            if speculative:  # speculation never asks the user for input; squash it
                raise SpeculationRefused(f"{self.name}: {tool} needs client input")
            return result_of(r, dt)  # not a latency sample: the call is not finished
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
