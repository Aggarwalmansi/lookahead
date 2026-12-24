"""The speculation engine's per-call loop (PRD 9.1, ADRs 0004, 0006, 0010).

A synchronous state machine. A runner (``engine.aio`` in production, the
property tests and the simulator elsewhere) performs the actual work and
reports back; the engine decides. Per real call:

1. ``on_call(call)`` looks the call up:
   - **HIT**: a DONE entry, or a cached result, that passes the commit snoop;
   - **WAIT**: an entry still in flight, a partial hit, which the runner
     awaits and then passes to ``resolve(entry_id)``;
   - **MISS**: the runner executes the call; ``cancel`` lists speculative
     jobs to stop because they contend for the same upstream.

   In **shadow** mode nothing is ever served. The would-be result is kept
   and compared with the real one in ``on_result`` (a mismatch on an E0/E1
   hit-eligible call is a correctness bug).
2. ``on_result(call, result)`` does the rest:
   - applies fences (an E4 write-set, or a full flush for unknown writes);
   - updates the latency and lead models;
   - asks the candidate source for proposals;
   - filters them through the policy;
   - prices them with the EV gate;
   - selects a subset under budget;
   - queues them.
3. ``ready()`` hands the runner the jobs that may start now. The runner
   calls ``begin(entry_id, content_root)`` before executing, which stamps
   the read-set, or defers the job while timestamps are racy. When the job
   ends it calls ``finish(entry_id, result)``, which re-stamps and squashes
   the entry if anything changed during the run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from lookahead.clock import Clock
from lookahead.effects.classify import Classification, Classifier, ServerRef
from lookahead.effects.config import Mode
from lookahead.effects.policy import BudgetMeter, Policy
from lookahead.effects.shell import cwd_is_plain
from lookahead.engine.arc import ARCCache, LFUCache, LRUCache, ResultCache
from lookahead.engine.buffer import Entry, SpeculativeBuffer, State
from lookahead.engine.coherence import DEFAULT_EXCLUDE, ReadSpec, Snooper, Stamp
from lookahead.engine.ev_gate import (
    Candidate,
    Context,
    Costs,
    LatencyModel,
    LeadModel,
    admit,
    expected_value,
)
from lookahead.engine.metrics import Metrics
from lookahead.engine.readsets import read_spec, write_paths
from lookahead.engine.scheduler import Job, Scheduler
from lookahead.engine.select import Budget, Item, select
from lookahead.engine.types import CandidateSource, ToolCall, ToolResult
from lookahead.ltf.schema import Effect

#: Classes whose real calls may change local state and so fence speculation
#: (PRD 7.3). E3 network reads change nothing local.
FENCING = frozenset({Effect.LOCAL_WRITE, Effect.EXTERNAL_EFFECT, Effect.UNKNOWN})


class Outcome(StrEnum):
    HIT = "hit"
    WAIT = "wait"
    MISS = "miss"


@dataclass(frozen=True)
class Lookup:
    outcome: Outcome
    result: ToolResult | None = None
    entry_id: int | None = None
    cancel: tuple[int, ...] = ()
    source: str = ""  # srb | cache


@dataclass
class EngineConfig:
    repo_root: str = ""
    max_candidates: int = 5
    cache: str = "arc"
    cache_bytes: int = 128 * 1024**2
    srb_entries: int = 16
    srb_bytes: int = 64 * 1024**2
    timeout_s: dict[Effect, float] = field(
        default_factory=lambda: {Effect.LOCAL_READ: 10.0, Effect.HERMETIC_COMPUTE: 600.0}
    )
    costs: Costs = field(default_factory=Costs)
    cpu_busy: float = 0.0  # set by the runner from load average
    sandbox_links: tuple[str, ...] = ()  # sandbox.link_stamp_dirs(repo)
    #: Returns the directories git ignores; tree stamps skip them. Re-run
    #: whenever an ignore file changes.
    ignored_dirs: Callable[[], frozenset[str]] | None = None
    #: Admission rule (PRD 12.3 gate sweep): ``ev`` (the EV gate), ``top1``
    #: (always the top proposal) or ``thr:<p>`` (every proposal with p >= threshold).
    #: Budgets and the knapsack apply in every case.
    gate: str = "ev"


@dataclass
class _Cached:
    result: ToolResult
    spec: ReadSpec
    stamp: Stamp


@dataclass
class _Shadow:
    digest: str
    effect: Effect
    entry_id: int | None


def make_cache(kind: str, nbytes: int) -> ResultCache[_Cached]:
    if kind == "lru":
        return LRUCache[_Cached](nbytes)
    if kind == "lfu":
        return LFUCache[_Cached](nbytes)
    if kind == "arc":
        return ARCCache[_Cached](nbytes)
    raise ValueError(f"unknown cache {kind!r}")


class Engine:
    def __init__(
        self,
        clock: Clock,
        snooper: Snooper,
        policy: Policy,
        classifier: Classifier | None = None,
        source: CandidateSource | None = None,
        config: EngineConfig | None = None,
        cache: ResultCache[_Cached] | None = None,
    ) -> None:
        self.clock = clock
        self.snooper = snooper
        self.policy = policy
        self.classifier = classifier or Classifier(policy.config)
        self.source = source
        self.config = config or EngineConfig()
        self.srb = SpeculativeBuffer(clock, self.config.srb_entries, self.config.srb_bytes)
        self.scheduler = Scheduler(clock)
        self.cache: ResultCache[_Cached] = cache or make_cache(
            self.config.cache, self.config.cache_bytes
        )
        self.meter = policy.meter or BudgetMeter(policy.config.budgets, clock)
        policy.meter = self.meter
        self.latency = LatencyModel()
        self.lead = LeadModel()
        self.metrics = Metrics()
        self._last_result_t: float | None = None
        self._shadow: dict[str, _Shadow] = {}
        self._shadow_wait: dict[int, str] = {}  # in-flight entry -> real call key
        self._shadow_real: dict[int, tuple[str, str]] = {}  # entry -> (real digest, tool)
        self._pre: dict[str, tuple[ReadSpec, Stamp]] = {}  # real E0 calls, for the cache
        self._class: dict[str, Classification] = {}
        self._pending_observe: tuple[ToolCall, ToolResult] | None = None
        #: MCP ``Tool.annotations`` by ``(server, tool)``, as the upstream listed them.
        self.annotations: dict[tuple[str, str], dict[str, object]] = {}
        self.tree_exclude: frozenset[str] = DEFAULT_EXCLUDE
        self.refresh_ignores()

    # -- helpers ----------------------------------------------------------------

    def refresh_ignores(self) -> None:
        if self.config.ignored_dirs is not None:
            try:
                self.tree_exclude = DEFAULT_EXCLUDE | self.config.ignored_dirs()
            except Exception:
                self.tree_exclude = DEFAULT_EXCLUDE  # conservative: walk everything

    def _ignore_file(self, path: str) -> bool:
        return path.rsplit("/", 1)[-1] == ".gitignore" or path == ".git/info/exclude"

    def _spec(self, call: ToolCall, c: Classification) -> ReadSpec | None:
        return read_spec(call, c, self.config.repo_root, self.tree_exclude,
                         self.config.sandbox_links)  # fmt: skip

    @property
    def mode(self) -> Mode:
        return self.policy.config.mode

    def classify(self, call: ToolCall) -> Classification:
        k = call.key
        c = self._class.get(k)
        if c is None:
            ann = self.annotations.get((call.server, call.tool))
            c = self.classifier.mcp(ServerRef(call.server, call.package), call.tool, call.args, ann)
            if len(self._class) > 4096:
                self._class.clear()
            self._class[k] = c
        return c

    def _squash(self, e: Entry, reason: str) -> None:
        if e.state in (State.ISSUED, State.PREDICTED):
            self.scheduler.drop(e.id)
        if e.state is State.IN_FLIGHT:
            self.scheduler.drop(e.id)
            self.meter.finish(0.0)
        self.metrics.squashes[reason.split(":", 1)[0]] += 1
        if e.state is State.DONE:
            self.metrics.cpu_seconds_wasted += e.cpu_s
            self.metrics.inr_wasted += e.cpu_s * self.config.costs.cpu_price_inr_per_s
        self.srb.squash(e, reason)

    def _valid(self, spec: ReadSpec, stamp: Stamp | None) -> str | None:
        if stamp is None:
            return "unstamped"
        return self.snooper.check(spec, stamp)

    # -- 1. lookup ---------------------------------------------------------------

    def on_call(self, call: ToolCall) -> Lookup:
        if self._pending_observe is not None:  # the previous result's prediction never ran
            self.predict_next()
        now = self.clock.monotonic()
        if self._last_result_t is not None:
            self.lead.observe(now - self._last_result_t)
            self._last_result_t = None
        self.metrics.real_calls += 1
        self._expire()
        c = self.classify(call)
        key = call.key
        if c.effect in (Effect.LOCAL_READ, Effect.HERMETIC_COMPUTE, Effect.NET_READ_TRUSTED):
            self.metrics.eligible_calls += 1
        serve = self.mode is Mode.ON
        e = self.srb.by_key(key)
        if e is not None:
            if e.state is State.DONE:
                bad = self._valid(e.spec, e.stamp)
                if bad is None:
                    self.metrics.useful += 1
                    if serve:
                        self.srb.commit(e)
                        self.metrics.hits += 1
                        saved = self.latency.predict(self._lkey(call), e.effect, self.config.costs)
                        self._saved(saved)
                        if e.stamp is not None:
                            self._cache_put(key, e.result, e.spec, e.stamp)
                        return Lookup(Outcome.HIT, e.result, e.id, source="srb")
                    self._shadow[key] = _Shadow(e.result.digest, e.effect, e.id)
                    self.metrics.shadow_would_hit += 1
                    self.srb.commit(e)
                else:
                    self._squash(e, f"coherence:{bad}")
            elif e.state in (State.ISSUED, State.IN_FLIGHT):
                if serve:
                    return Lookup(Outcome.WAIT, entry_id=e.id)
                if e.state is State.IN_FLIGHT:
                    # Stamped before this call; if still valid when it finishes, the read-set
                    # was constant across the call, so compare then (as `on` would serve it).
                    self.metrics.shadow_would_partial += 1
                    self._shadow_wait[e.id] = key
                else:
                    # Not started: `on` would start it now; shadow cannot replay that.
                    self._squash(e, "shadow_not_started")
            else:
                self._squash(e, "superseded")
        if c.effect is Effect.LOCAL_READ and key not in self._shadow:
            hit = self.cache.get(key)
            if hit is not None:
                bad = self._valid(hit.spec, hit.stamp)
                if bad is None:
                    if serve:
                        self.metrics.cache_hits += 1
                        return Lookup(Outcome.HIT, hit.result, source="cache")
                    self._shadow[key] = _Shadow(hit.result.digest, c.effect, None)
                    self.metrics.shadow_would_hit += 1
                else:
                    self.cache.discard(key)
            spec = self._spec(call, c)
            if spec is not None and not spec.trees:
                self._pre[key] = (spec, self.snooper.stamp(spec))
        self.metrics.misses += 1
        cancel = self.scheduler.real_started(call.upstream)
        for i in cancel:
            ent = self.srb.get(i)
            if ent is not None:
                self._squash(ent, "contention")
        return Lookup(Outcome.MISS, cancel=tuple(cancel))

    def resolve(self, entry_id: int, call: ToolCall) -> Lookup:
        """After awaiting a WAIT entry: serve it if it is DONE and valid."""
        e = self.srb.get(entry_id)
        if e is not None and e.state is State.DONE and self._valid(e.spec, e.stamp) is None:
            self.srb.commit(e)
            self.metrics.partial_hits += 1
            self.metrics.useful += 1
            if e.started_at is not None and e.done_at is not None:
                self._saved(max(0.0, e.done_at - e.started_at))
            return Lookup(Outcome.HIT, e.result, e.id, source="srb")
        if e is not None and e.state not in (State.COMMITTED,):
            self._squash(e, "coherence:partial")
        self.metrics.misses += 1
        cancel = self.scheduler.real_started(call.upstream)
        return Lookup(Outcome.MISS, cancel=tuple(cancel))

    def _saved(self, seconds: float) -> None:
        self.metrics.seconds_saved += seconds
        self.metrics.inr_saved += seconds * self.config.costs.v_t

    def _lkey(self, call: ToolCall) -> str:
        cls = str(call.args.get("command", "")) if call.tool == "run_tests" else ""
        return f"{call.server}/{call.tool}/{cls}"

    def _cache_put(self, key: str, result: ToolResult, spec: ReadSpec, stamp: Stamp) -> None:
        if spec.trees or spec.content is not None or self.snooper.racy_until(stamp) is not None:
            return
        self.cache.put(key, _Cached(result, spec, stamp), max(1, result.nbytes))

    # -- 2. after the real result ------------------------------------------------------

    def on_result(
        self, call: ToolCall, result: ToolResult, executed: bool = True, admit: bool = True
    ) -> list[Entry]:
        """Record the real result; returns newly queued entries.

        Fences, shadow comparison and caching happen here, before the result
        is returned. With ``admit=False``, prediction and admission are left
        to :meth:`predict_next`, which a runner calls after the reply is sent.
        That keeps predictor inference off the agent's critical path.
        """
        c = self.classify(call)
        key = call.key
        if executed:
            self.scheduler.real_finished(call.upstream)
            self.latency.observe(self._lkey(call), result.duration_s)
        sh = self._shadow.pop(key, None)
        if sh is not None and executed:
            self.metrics.shadow_compared += 1
            self.metrics.shadow_by_tool[call.tool] += 1
            if sh.digest != result.digest:
                self.metrics.shadow_mismatches += 1
                self.metrics.shadow_mismatch_by_tool[call.tool] += 1
        for eid, k in list(self._shadow_wait.items()):
            if k == key and executed:
                del self._shadow_wait[eid]
                self._shadow_real[eid] = (result.digest, call.tool)
        pre = self._pre.pop(key, None)
        if pre is not None and executed and result.ok:
            self._cache_put(key, result, pre[0], pre[1])
        if c.effect in FENCING:
            self._fence(call, c)
        self._last_result_t = self.clock.monotonic()
        self._pending_observe = (call, result)
        return self.predict_next() if admit else []

    def predict_next(self) -> list[Entry]:
        """Feed the last result to the candidate source and admit candidates."""
        pending, self._pending_observe = self._pending_observe, None
        if pending is None:
            return []
        if self.source is not None:
            self.source.observe(*pending)
        return self._admit()

    def _fence(self, call: ToolCall, c: Classification) -> None:
        paths = write_paths(call, c, self.config.repo_root)
        if paths is None or any(self._ignore_file(p) for p in paths):
            self.refresh_ignores()
        if paths is None:
            for e in self.srb:
                self._squash(e, "fence:flush")
            self.cache.clear()
            return
        for e in self.srb:
            if any(e.spec.touches(p) for p in paths):
                self._squash(e, "fence:write")
        # Cached results need no fence: every cache hit is re-validated by the snoop.

    def _admit(self) -> list[Entry]:
        if self.mode is Mode.OFF or self.source is None:
            return []
        proposals = self.source.propose()[: self.config.max_candidates]
        ctx = Context(
            t_lead_s=self.lead.predict(),
            cpu_busy=self.config.cpu_busy,
            upstream_full=frozenset(n for n, u in self.scheduler.upstreams.items() if u.full),
        )
        items: list[Item] = []
        pending: dict[str, tuple[Any, ReadSpec, Effect, float]] = {}
        for prop in proposals:
            key = prop.call.key
            if key in pending or self.srb.by_key(key) is not None:
                continue
            c = self.classify(prop.call)
            d = self.policy.decide(c, prop.call.args, prop.sources)
            if not d.speculate:
                self.metrics.refused[d.reason.split(" ", 1)[0]] += 1
                continue
            if not self._cwd_ok(c):
                self.metrics.refused["cwd"] += 1
                continue
            spec = self._spec(prop.call, c)
            if spec is None:
                continue
            lat = self.latency.predict(self._lkey(prop.call), c.effect, self.config.costs)
            cpu = lat if prop.call.upstream == "local" else 0.0
            cand = Candidate(key, self._lkey(prop.call), c.effect, prop.p, cpu, 0.0,
                             prop.call.upstream)  # fmt: skip
            v = expected_value(cand, lat, ctx, self.config.costs)
            gate = self.config.gate
            if gate == "ev":
                if not admit(v):
                    continue
                value = v.ev
            elif gate == "top1":
                if pending or items:
                    break
                value = 1.0
            elif gate.startswith("thr:"):
                if prop.p < float(gate[4:]):
                    continue
                value = prop.p
            else:
                raise ValueError(f"unknown gate {gate!r}")
            items.append(Item(key, value, cpu, prop.call.upstream))
            pending[key] = (prop, spec, c.effect, v.ev)
        b = self.policy.config.budgets
        budget = Budget(
            slots=max(0, b.max_concurrent - self.meter.running - len(self.scheduler.queue)),
            cpu_s=max(0.0, b.cpu_seconds_per_minute - self.meter.cpu_last_minute()),
            tokens={},
        )
        out: list[Entry] = []
        for it in select(items, budget):
            prop, spec, eff, ev = pending[it.key]
            e = self.srb.add(it.key, prop.call, eff, prop.p, ev, spec)
            if e is None:
                continue
            self.srb.issue(e)
            self.metrics.speculations_issued += 1
            self.scheduler.submit(Job(e.id, ev, prop.call.upstream))
            out.append(e)
        return out

    def _cwd_ok(self, c: Classification) -> bool:
        """No part of a leading ``cd DIR`` is a symlink or missing (ADR 0033)."""
        return c.shell is None or cwd_is_plain(c.shell.cwd, self._kind)

    def _kind(self, path: str) -> str | None:
        s = self.snooper.fs.stat(path)
        return s.kind if s is not None else None

    # -- 3. running speculations ----------------------------------------------------------

    def ready(self) -> list[Entry]:
        """Entries the runner should start now (call ``begin`` on each)."""
        self._expire()
        jobs = self.scheduler.next_jobs(self.policy.config.budgets.max_concurrent)
        out = []
        for j in jobs:
            e = self.srb.get(j.id)
            if e is None or e.state is not State.ISSUED:
                self.scheduler.drop(j.id)
                continue
            out.append(e)
        return out

    def begin(self, entry_id: int, content_root: str | None = None) -> bool:
        """Stamp the read-set just before execution. ``False``: deferred or gone.

        ``content_root`` is the content root of the sandbox copy (E1).
        """
        e = self.srb.get(entry_id)
        if e is None or e.state is not State.ISSUED:
            self.scheduler.drop(entry_id)
            return False
        stamp = self.snooper.stamp(e.spec, content_root)
        if not self._cwd_ok(self.classify(e.call)):  # changed since admission
            self.scheduler.drop(e.id)
            self._squash(e, "cwd")
            return False
        until = self.snooper.racy_until(stamp)
        if until is not None:
            self.scheduler.drop(e.id)
            wait_s = max(0.0, (until - self.snooper.fs.now_ns()) / 1e9)
            self.scheduler.submit(Job(e.id, e.ev, e.call.upstream,
                                      self.clock.monotonic() + wait_s))  # fmt: skip
            self.metrics.squashes["deferred_racy"] += 1
            return False
        self.srb.start(e, stamp)
        self.meter.start()
        self.metrics.speculations_started += 1
        return True

    def finish(self, entry_id: int, result: ToolResult) -> bool:
        """Record a finished speculation; ``False`` if it was squashed."""
        e = self.srb.get(entry_id)
        self.scheduler.finished(entry_id)
        if e is None or e.state is not State.IN_FLIGHT:
            return False
        self.meter.finish(result.cpu_s)
        self.metrics.speculations_done += 1
        # ``ok=False`` (a failing test run, a missing file) is still a
        # deterministic result of the read-set and is kept. A crash of the
        # tool itself never gets here: the runner calls ``fail``.
        content = next((v for k, _, v in (e.stamp.parts if e.stamp else ()) if k == "c"), None)
        after = self.snooper.stamp(e.spec, content)
        bad = e.stamp.diff(after) if e.stamp is not None else "unstamped"
        if bad is not None:
            self.metrics.cpu_seconds_wasted += result.cpu_s
            self.srb.squash(e, f"changed_during_run:{bad}")
            self.metrics.squashes["changed_during_run"] += 1
            return False
        self.srb.done(e, result, result.nbytes, result.cpu_s)
        real = self._shadow_real.pop(e.id, None)
        if real is not None:
            if self._valid(e.spec, e.stamp) is None:
                self.metrics.shadow_compared += 1
                self.metrics.shadow_by_tool[real[1]] += 1
                self.metrics.useful += 1
                if real[0] != result.digest:
                    self.metrics.shadow_mismatches += 1
                    self.metrics.shadow_mismatch_by_tool[real[1]] += 1
                self.srb.commit(e)
            else:
                self._squash(e, "coherence:shadow_partial")
        return True

    def fail(self, entry_id: int, reason: str) -> None:
        e = self.srb.get(entry_id)
        self.scheduler.finished(entry_id)
        if e is None or e.state in (State.COMMITTED,):
            return
        if e.state is State.IN_FLIGHT:
            self.meter.finish(0.0)
            self.srb.squash(e, reason)
            self.metrics.squashes[reason.split(":", 1)[0]] += 1
        elif e.state in (State.ISSUED, State.PREDICTED, State.DONE):
            self._squash(e, reason)

    def on_fs_event(self, path: str, structural: bool = False) -> None:
        """A watcher event: bump generations and squash DONE entries early."""
        self.snooper.gens.bump(path, structural)
        if self._ignore_file(path):
            self.refresh_ignores()
        for e in self.srb.in_state(State.DONE):
            if e.spec.touches(path):
                self._squash(e, "watcher")

    def end_turn(self) -> None:
        for e in self.srb:
            self._squash(e, "turn_end")
        self._shadow.clear()
        self._shadow_wait.clear()
        self._shadow_real.clear()

    def _expire(self) -> None:
        for e in self.srb.expire_due():
            self.metrics.squashes["ttl"] += 1
            del e
        now = self.clock.monotonic()
        for e in self.srb.in_state(State.IN_FLIGHT):
            limit = self.config.timeout_s.get(e.effect, 30.0)
            if e.started_at is not None and now - e.started_at > limit:
                self._squash(e, "timeout")

    def timed_out(self) -> list[int]:
        """In-flight entries the runner should cancel (already squashed)."""
        before = {e.id for e in self.srb.in_state(State.IN_FLIGHT)}
        self._expire()
        after = {e.id for e in self.srb.in_state(State.IN_FLIGHT)}
        return sorted(before - after)
