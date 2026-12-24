"""asyncio runner: drives the engine with real execution (PRD 9.1, 9.5).

``Runner.call(call)`` is what the gateway (day 10) calls for every agent
tool call. It does the following:

* looks the call up in the engine;
* serves a hit;
* awaits an in-flight speculation (a partial hit);
* or executes the call, cancelling speculative jobs that contend for the
  same upstream;

then reports the result and launches newly admitted speculations as
background tasks. Blocking work (file reads, subprocesses, sandbox syncs)
runs in worker threads.

The engine's decisions are synchronous and run on the event-loop thread
only, so no engine state is shared between threads. Watcher events are
marshalled onto the loop with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable

from lookahead.engine.buffer import Entry, State
from lookahead.engine.engine import Engine, Outcome
from lookahead.engine.executor import LocalTools
from lookahead.engine.sandbox import Sandbox
from lookahead.engine.types import BUILTIN_SERVER, ToolCall, ToolResult
from lookahead.engine.watcher import Watcher
from lookahead.ltf.schema import Effect

#: ``upstream(call, speculative)`` executes a non-built-in call.
Upstream = Callable[[ToolCall, bool], Awaitable[ToolResult]]


class Runner:
    def __init__(
        self,
        engine: Engine,
        tools: LocalTools,
        sandbox: Sandbox | None = None,
        upstream: Upstream | None = None,
        watch: bool = True,
        poll_s: float = 0.02,
    ) -> None:
        self.engine = engine
        self.tools = tools
        self.sandbox = sandbox
        self.upstream = upstream
        self.poll_s = poll_s
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._watch = watch
        self._watcher: Watcher | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._sandbox_lock = asyncio.Lock()

    async def __aenter__(self) -> Runner:
        loop = asyncio.get_running_loop()
        if self._watch:
            self._watcher = Watcher(
                self.tools.repo, self.engine.on_fs_event, loop.call_soon_threadsafe
            )
            self._watcher.start()
        self._pump_task = asyncio.create_task(self._pump_forever())
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._pump_task is not None:
            self._pump_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump_task
        for t in list(self._tasks.values()):
            t.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        if self._watcher is not None:
            self._watcher.stop()

    # -- execution ----------------------------------------------------------------

    async def _execute(
        self, call: ToolCall, sandbox: Sandbox | None = None, speculative: bool = False
    ) -> ToolResult:
        if call.server == BUILTIN_SERVER:
            return await asyncio.to_thread(self.tools.run, call, sandbox)
        if self.upstream is None:
            raise RuntimeError(f"no upstream for {call.server}")
        return await self.upstream(call, speculative)

    async def call(self, call: ToolCall) -> tuple[ToolResult, str]:
        """Run one real call; returns ``(result, outcome)`` (hit, partial, miss)."""
        lk = self.engine.on_call(call)
        outcome = "hit"
        if lk.outcome is Outcome.WAIT and lk.entry_id is not None:
            task = self._tasks.get(lk.entry_id)
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(task)
            lk = self.engine.resolve(lk.entry_id, call)
            outcome = "partial"
        for i in lk.cancel:
            t = self._tasks.pop(i, None)
            if t is not None:
                t.cancel()
        if lk.outcome is Outcome.HIT and lk.result is not None:
            result, executed = lk.result, False
        else:
            outcome = "miss"
            result, executed = await self._execute(call), True
        self.engine.on_result(call, result, executed=executed, admit=False)
        asyncio.get_running_loop().call_soon(self._predict_and_launch)
        return result, outcome

    def _predict_and_launch(self) -> None:
        """Runs right after the reply: prediction is off the critical path."""
        try:
            self.engine.predict_next()
        except Exception:  # a predictor failure only costs speculation
            self.engine.metrics.squashes["predictor_error"] += 1
        self._launch()

    # -- speculation ----------------------------------------------------------------

    def _launch(self) -> None:
        for e in self.engine.ready():
            self._tasks[e.id] = asyncio.create_task(self._speculate(e))
        for i in self.engine.timed_out():
            t = self._tasks.pop(i, None)
            if t is not None:
                t.cancel()

    async def _speculate(self, e: Entry) -> None:
        try:
            root: str | None = None
            sandbox = None
            if e.effect is Effect.HERMETIC_COMPUTE:
                if self.sandbox is None:
                    self.engine.fail(e.id, "no_sandbox")
                    return
                async with self._sandbox_lock:  # one E1 job per sandbox at a time
                    sync = await asyncio.to_thread(self.sandbox.sync)
                    if sync.uncopied is not None:  # a test could need it (ADR 0034)
                        self.engine.fail(e.id, "uncopied")
                        return
                    root = sync.content_root
                    shell = self.engine.classify(e.call).shell
                    if shell is not None and not self.sandbox.allows_cwd(shell.cwd):
                        self.engine.fail(e.id, "cwd")
                        return
                    if not self.engine.begin(e.id, root):
                        return
                    result = await self._execute(e.call, self.sandbox, speculative=True)
            else:
                if not self.engine.begin(e.id, None):
                    return
                result = await self._execute(e.call, sandbox, speculative=True)
            self.engine.finish(e.id, result)
        except asyncio.CancelledError:
            self.engine.fail(e.id, "cancelled")
            raise
        except Exception as ex:  # a failed speculation is never fatal
            self.engine.fail(e.id, f"error:{type(ex).__name__}")
        finally:
            self._tasks.pop(e.id, None)

    async def _pump_forever(self) -> None:
        """Start deferred jobs when their time comes; refresh the CPU load."""
        ncpu = os.cpu_count() or 1
        while True:
            await asyncio.sleep(self.poll_s)
            with contextlib.suppress(OSError):
                self.engine.config.cpu_busy = os.getloadavg()[0] / ncpu
            if self.engine.scheduler.queue or self.engine.srb.in_state(State.IN_FLIGHT):
                self._launch()

    async def idle(self, timeout_s: float = 30.0) -> None:
        """Wait until no speculation is queued or running (tests, replay)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout_s
        await asyncio.sleep(0)  # let the deferred prediction run first
        while (
            self._tasks or self.engine.scheduler.queue or self.engine._pending_observe
        ) and loop.time() < end:
            await asyncio.sleep(self.poll_s)
