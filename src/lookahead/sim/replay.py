"""Discrete-event replay of one session through the real engine (PRD 12.1, ADR 0022).

**Events.** A min-heap of ``(time, seq, event)``, where an event is one
of:
- ``LLM_DONE``: a step's model call ends, and the step's recorded tool
  calls are issued together, in parallel;
- ``TOOL_DONE``: a real call ends; its writes apply, and the engine
  records the result and admits speculations;
- ``SPEC_DONE``: a speculative call ends;
- ``WAKE``: a job deferred by the racy-timestamp rule may start;
- ``FILE_CHANGE``: is applied at the ``TOOL_DONE`` of a recorded write;
  datasets record no external edits.

**The agent is the trace.** It issues exactly the recorded calls after the
recorded (or drawn) LLM time. The next step's model call starts when every
call of the current step has returned. Because speculation is lossless,
the agent's behaviour does not depend on it.

**The engine is production's.** It is :class:`~lookahead.engine.engine.Engine`
with:
- a :class:`~lookahead.clock.VirtualClock`;
- a :class:`~lookahead.engine.fsview.MemoryFileSystem`, one file per path
  hash, with coarse mtimes;
- the effect registry and policy;
- the predictor through :class:`PredictorSource`.

Only the clock, the file system and the executor are swapped.

**Durations:**
- **Real calls** use the recorded execution time; for traces without
  timing, a draw from the latency models, made once per call per seed.
- **LLM steps** use the recorded time, or a draw.
- **Speculative calls** use the duration of the matching later real call
  when one exists (same ``sig``), else a draw for the candidate's tool.
- **Scale.** Every tool duration is multiplied by ``latency_scale``
  (sweep S1).

**Results and stale hits.** A tool's result is ``sig`` plus the version
of what it reads: the file's content for ``file``, a global write counter
for ``tree`` and ``test``. A served result that differs from the result
the call would return at that moment is a **stale hit**, and must be 0.

**Strict causality.** The predictor sees only completed calls. The oracle
predictor alone looks ahead, by design.
"""

from __future__ import annotations

import heapq
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lookahead.clock import VirtualClock
from lookahead.effects.config import Budgets, EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.buffer import State
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig, Outcome
from lookahead.engine.ev_gate import Costs
from lookahead.engine.fsview import MemoryFileSystem
from lookahead.engine.types import Proposal, ToolCall, ToolResult
from lookahead.ltf.schema import Effect
from lookahead.predict.events import Call
from lookahead.sim.latency_models import LatencyModels
from lookahead.sim.trace import SPECULABLE_KINDS, SimCall, SimSession, engine_call, kind_of

LLM_DONE, TOOL_DONE, SPEC_DONE, WAKE = "LLM_DONE", "TOOL_DONE", "SPEC_DONE", "WAKE"
SHELL_FILE = "__shell__"  # written by an unknown write: every tree/content read changes


@dataclass(frozen=True)
class SimConfig:
    name: str = "ev"
    predictor: str = "MIX"  # M0..M4, MIX, oracle, none
    gate: str = "ev"  # ev | top1 | thr:<p>
    latency_scale: float = 1.0
    max_concurrent: int = 2
    cpu_per_min: float = 30.0
    cache: str = "arc"
    coherence: str = "full"  # full | none (ablation: shows stale hits)
    risk_aversion: float = 1.0
    seed: int = 0


@dataclass
class SessionResult:
    session_id: str
    source: str
    agent: str
    repo_id: str
    config: str
    n_steps: int
    n_calls: int
    eligible: int
    baseline_s: float
    sim_s: float
    hideable_s: float
    hits: int
    partial_hits: int
    cache_hits: int
    issued: int
    done: int
    useful: int
    stale_hits: int
    cpu_wasted_s: float
    timing: str
    latency_version: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def speedup(self) -> float:
        return self.baseline_s / self.sim_s if self.sim_s > 0 else 1.0

    @property
    def ceiling(self) -> float:
        rest = self.baseline_s - self.hideable_s
        return self.baseline_s / rest if rest > 0 else float("inf")


class _NoCoherence(Snooper):
    """Ablation only: every stamp checks as valid (PRD 12.3, coherence: none);
    used with :class:`_NoCoherenceEngine`, which also drops fences."""

    def check(self, spec: Any, recorded: Any) -> str | None:
        return None

    def racy_until(self, stamp: Any) -> int | None:
        return None


class _NoCoherenceEngine(Engine):
    """Ablation only: no fences either, so nothing ever invalidates a result."""

    def _fence(self, call: ToolCall, c: Any) -> None:
        return

    def on_fs_event(self, path: str, structural: bool = False) -> None:
        return


class PredictorSource:
    """The day-7 predictor over the trace's own events, strictly causal.

    A candidate becomes a runnable call only as the live gateway can make
    one (``engine.predictor.BundleSource``):
    - its ``sig`` was already called in this session; or
    - it is a ``read_file`` whose path hash appeared in an earlier call or
      output.
    """

    def __init__(self, predictor: Any, agent: str) -> None:
        self.predictor = predictor
        self.agent = agent
        self.state = predictor.start(agent)
        self.seen: dict[str, ToolCall] = {}
        self.seen_kind: dict[str, str] = {}
        self.paths: set[str] = set()
        self.by_key: dict[str, Call] = {}

    def register(self, sc: SimCall) -> ToolCall:
        tc = sc.engine_call()
        self.by_key[tc.key] = sc.event
        return tc

    def observe_event(self, ev: Call, tc: ToolCall | None) -> None:
        self.predictor.update(self.state, ev)
        if tc is not None:
            self.seen[ev.sig] = tc
        if ev.path:
            self.paths.add(ev.path)
        self.paths.update(ev.mentions)

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        ev = self.by_key.get(call.key)
        if ev is not None:
            self.observe_event(ev, call)

    def propose(self) -> list[Proposal]:
        _, cands = self.predictor.predict(self.state, self.agent)
        out = []
        for c in cands:
            tc = self.seen.get(c.sig)
            if tc is None and c.tool == "read_file" and c.path in self.paths:
                tc = engine_call("file", c.sig, c.path)
            if tc is not None:
                out.append(Proposal(tc, c.p, c.sources))
        return out


class OracleSource:
    """Proposes the session's actual next calls with p = 1 (an upper bound)."""

    def __init__(self, upcoming: Callable[[], list[SimCall]]) -> None:
        self.upcoming = upcoming

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        pass

    def propose(self) -> list[Proposal]:
        return [
            Proposal(sc.engine_call(), 1.0, ("oracle",))
            for sc in self.upcoming()
            if sc.kind in SPECULABLE_KINDS
        ]


def simulate(
    sess: SimSession,
    cfg: SimConfig,
    latency: LatencyModels,
    predictor_factory: Callable[[str], Any] | None = None,
) -> SessionResult:
    rng = random.Random(f"{cfg.seed}:{sess.session_id}")
    scale = cfg.latency_scale
    # Durations: drawn once per call per seed (common random numbers across configs).
    dur: dict[tuple[int, int], float] = {}
    llm: list[float] = []
    for st in sess.steps:
        llm.append(st.llm_s if st.llm_s is not None else latency.llm_draw(sess.model, rng).seconds)
        for j, c in enumerate(st.calls):
            d = c.recorded_s if c.recorded_s is not None else latency.tool_draw(c.tool, rng).seconds
            dur[(st.index, j)] = d * scale
    future_dur: dict[str, list[float]] = {}
    for st in sess.steps:
        for j, c in enumerate(st.calls):
            future_dur.setdefault(c.sig, []).append(dur[(st.index, j)])
    spec_rng = random.Random(f"{cfg.seed}:{sess.session_id}:spec")

    clock = VirtualClock(start=0.0, wall_origin=1.0e9)
    fs = MemoryFileSystem(clock, granularity_ns=10_000_000)
    version = {"global": 0, "n": 0}

    snooper_cls = _NoCoherence if cfg.coherence == "none" else Snooper
    snooper = snooper_cls(fs, granularity_ns=50_000_000)
    mode = Mode.OFF if cfg.predictor == "none" else Mode.ON
    effects = EffectsConfig(
        mode=mode,
        budgets=Budgets(max_concurrent=cfg.max_concurrent, cpu_seconds_per_minute=cfg.cpu_per_min),
        overrides={"mcp:sim:inert": Effect.LOCAL_READ},
    )
    econf = EngineConfig(
        repo_root="/repo",
        gate=cfg.gate,
        cache=cfg.cache,
        costs=Costs(risk_aversion=cfg.risk_aversion),
    )
    pos = {"step": 0}

    def upcoming() -> list[SimCall]:
        # Proposals are made when a call of step ``pos`` returns, before ``pos``
        # moves on; every call of that step is already issued, so the next calls
        # start at step ``pos + 1`` (day 13: including step ``pos`` made the
        # oracle re-run the call that had just returned; CORRECTIONS 58).
        i = pos["step"] + 1
        out: list[SimCall] = []
        for st in sess.steps[i : i + 2]:
            out.extend(st.calls)
        return out[:5]

    source: Any
    if cfg.predictor == "oracle":
        source = OracleSource(upcoming)
    elif cfg.predictor == "none" or predictor_factory is None:
        source = None
    else:
        source = PredictorSource(predictor_factory(cfg.predictor), sess.agent)
    engine_cls = _NoCoherenceEngine if cfg.coherence == "none" else Engine
    engine = engine_cls(clock, snooper, Policy(effects), source=source, config=econf)

    # -- the world's truth --------------------------------------------------------------

    def truth(tc: ToolCall) -> str:
        sig = str(tc.args.get("sig") or tc.args.get("pattern"))
        if tc.tool == "read_file":
            data = fs.read_bytes(str(tc.args["path"]))
            return f"{sig}#{data.decode() if data else '-'}"
        return f"{sig}#{version['global']}"

    def apply_write(sc: SimCall) -> None:
        version["n"] += 1
        version["global"] += 1
        if sc.kind == "write" and sc.path:
            fs.write(sc.path, str(version["n"]))
        else:
            fs.write(SHELL_FILE, str(version["n"]))

    # -- event loop ------------------------------------------------------------------------

    heap: list[tuple[float, int, str, Any]] = []
    seqn = [0]

    def push(t: float, kind: str, payload: Any) -> None:
        seqn[0] += 1
        heapq.heappush(heap, (t, seqn[0], kind, payload))

    spec_jobs: dict[int, tuple[float, str, float]] = {}  # entry -> (done_at, value, cpu)
    waiting: dict[int, list[tuple[SimCall, ToolCall, int, float]]] = {}
    pending_calls = {"n": 0}
    stats = {"stale": 0, "served": 0}
    t_end = [0.0]
    deferred_wake = [False]

    def spec_duration(tc: ToolCall, kind: str) -> float:
        sig = str(tc.args.get("sig") or tc.args.get("pattern"))
        xs = future_dur.get(sig)
        if xs:
            return xs[0]
        tool = {"file": "read_file", "tree": "search_text", "test": "run_tests"}.get(kind, "other")
        return latency.tool_draw(tool, spec_rng).seconds * scale

    def kind_of_call(tc: ToolCall) -> str:
        return {"read_file": "file", "search_text": "tree", "run_tests": "test"}.get(
            tc.tool, "unknown"
        )

    def start_ready(now: float) -> None:
        for e in engine.ready():
            if not engine.begin(e.id):
                if not deferred_wake[0]:
                    deferred_wake[0] = True
                    push(now + 0.06, WAKE, None)
                continue
            k = kind_of_call(e.call)
            d = spec_duration(e.call, k)
            cpu = d if k in ("test", "tree") else 0.0
            spec_jobs[e.id] = (now + d, truth(e.call), cpu)
            push(now + d, SPEC_DONE, e.id)

    def finish_real(
        sc: SimCall, tc: ToolCall, now: float, executed: bool, d: float, served: ToolResult | None
    ) -> None:
        if served is not None:
            stats["served"] += 1
            if served.content != truth(tc):
                stats["stale"] += 1
        if sc.kind in ("write", "unknown"):
            apply_write(sc)
        res = served or ToolResult.of(truth(tc), True, d, d if sc.kind in ("test", "tree") else 0.0)
        engine.on_result(tc, res, executed=executed)
        start_ready(now)
        pending_calls["n"] -= 1
        t_end[0] = max(t_end[0], now)
        if pending_calls["n"] == 0:
            pos["step"] += 1
            nxt = pos["step"]
            if nxt < len(sess.steps):
                push(now + llm[nxt], LLM_DONE, nxt)

    def issue_step(i: int, now: float) -> None:
        st = sess.steps[i]
        if not st.calls:
            if isinstance(source, PredictorSource):
                end_ev = next((e for e in sess.seq.events if e.step == st.index and e.is_end), None)
                if end_ev is not None:
                    source.observe_event(end_ev, None)
            t_end[0] = max(t_end[0], now)
            pos["step"] += 1
            if pos["step"] < len(sess.steps):
                push(now + llm[pos["step"]], LLM_DONE, pos["step"])
            return
        pending_calls["n"] = len(st.calls)
        for j, sc in enumerate(st.calls):
            tc = source.register(sc) if isinstance(source, PredictorSource) else sc.engine_call()
            d = dur[(st.index, j)]
            lk = engine.on_call(tc)
            if lk.outcome is Outcome.HIT and lk.result is not None:
                push(now, TOOL_DONE, (sc, tc, False, 0.0, lk.result))
            elif lk.outcome is Outcome.WAIT and lk.entry_id is not None:
                e = engine.srb.get(lk.entry_id)
                if e is not None and e.state is State.IN_FLIGHT and lk.entry_id in spec_jobs:
                    waiting.setdefault(lk.entry_id, []).append((sc, tc, j, d))
                else:  # queued, not started: the live runner has no task to await
                    lk2 = engine.resolve(lk.entry_id, tc)
                    if lk2.outcome is Outcome.HIT and lk2.result is not None:
                        push(now, TOOL_DONE, (sc, tc, False, 0.0, lk2.result))
                    else:
                        push(now + d, TOOL_DONE, (sc, tc, True, d, None))
            else:
                push(now + d, TOOL_DONE, (sc, tc, True, d, None))

    push(llm[0] if sess.steps else 0.0, LLM_DONE, 0)
    while heap:
        t, _, kind, payload = heapq.heappop(heap)
        clock.set(max(t, clock.monotonic()))
        now = clock.monotonic()
        if kind == LLM_DONE:
            issue_step(payload, now)
        elif kind == TOOL_DONE:
            sc, tc, executed, d, served = payload
            finish_real(sc, tc, now, executed, d, served)
        elif kind == SPEC_DONE:
            eid = payload
            _done_at, value, cpu = spec_jobs.pop(eid)
            engine.finish(eid, ToolResult.of(value, True, 0.0, cpu))
            for sc, tc, _j, d in waiting.pop(eid, []):
                lk = engine.resolve(eid, tc)
                if lk.outcome is Outcome.HIT and lk.result is not None:
                    push(now, TOOL_DONE, (sc, tc, False, 0.0, lk.result))
                else:
                    push(now + d, TOOL_DONE, (sc, tc, True, d, None))
            start_ready(now)
        elif kind == WAKE:
            deferred_wake[0] = False
            start_ready(now)

    # Baseline: the same trace with no speculation is analytic.
    baseline = 0.0
    hideable = 0.0
    for i, st in enumerate(sess.steps):
        baseline += llm[i] + _critical_path(st, dur)
        # Amdahl (PRD 6.2): a step's speculable calls can overlap the LLM call before them.
        spec_d = [dur[(st.index, j)] for j, c in enumerate(st.calls) if c.kind in SPECULABLE_KINDS]
        hideable += min(max(spec_d, default=0.0), llm[i])
    m = engine.metrics
    # Speculations still unused when the session ends were wasted too.
    leftover_cpu = sum(e.cpu_s for e in engine.srb if e.state is State.DONE)
    eligible = sum(1 for st in sess.steps for c in st.calls if c.kind in SPECULABLE_KINDS)
    return SessionResult(
        session_id=sess.session_id,
        source=sess.source,
        agent=sess.agent,
        repo_id=sess.repo_id,
        config=cfg.name,
        n_steps=len(sess.steps),
        n_calls=sess.n_calls,
        eligible=eligible,
        baseline_s=baseline,
        sim_s=max(t_end[0], 1e-9) if sess.steps else 0.0,
        hideable_s=min(hideable, baseline),
        hits=m.hits,
        partial_hits=m.partial_hits,
        cache_hits=m.cache_hits,
        issued=m.speculations_issued,
        done=m.speculations_done,
        useful=m.useful,
        stale_hits=stats["stale"],
        cpu_wasted_s=m.cpu_seconds_wasted + leftover_cpu,
        timing=sess.timing,
        latency_version=latency.version,
    )


def _critical_path(st: Any, dur: dict[tuple[int, int], float]) -> float:
    """Recorded calls of a step run in parallel: the step takes the longest one."""
    return max((dur[(st.index, j)] for j in range(len(st.calls))), default=0.0)


__all__ = ["OracleSource", "PredictorSource", "SessionResult", "SimConfig", "kind_of", "simulate"]
