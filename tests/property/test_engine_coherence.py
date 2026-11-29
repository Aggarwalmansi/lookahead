"""Day-9 acceptance: no stale result over random interleavings (PRD 9.8, 16.1).

The engine runs against a :class:`MemoryFileSystem` with coarse (10 ms)
timestamps. Each Hypothesis example is one interleaving of:

* agent calls (reads, listings, searches, git status, test runs);
* agent writes (known write-set) and unknown shell writes;
* external edits that bypass the engine, often in the same timestamp tick
  and with the same size;
* watcher events that arrive late or never;
* speculative jobs that start, read and finish at arbitrary points;
* clock ticks and turn ends.

**Oracle.** A non-speculative executor: every result the engine serves must
equal the tool function evaluated on the file system at the moment of the
real call. In shadow mode nothing is served, and the shadow comparison
must find zero mismatches.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from hypothesis import HealthCheck, Phase, event, find, given, settings
from hypothesis import strategies as st

from lookahead.clock import VirtualClock
from lookahead.effects.config import Budgets, EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.buffer import State
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig, Outcome
from lookahead.engine.fsview import MemoryFileSystem
from lookahead.engine.merkle import MerkleTree
from lookahead.engine.readsets import SANDBOX_EXCLUDE
from lookahead.engine.types import BUILTIN_PACKAGE, Proposal, ToolCall, ToolResult, digest

MS = 1_000_000
PATHS = ["a.py", "b.py", "src/c.py", "src/d.txt", "src/new.py"]
DIRS = ["", "src"]
CONTENTS = ["x1", "x2", "y1", "yy", "x", "x1\nx2"]


def call_for(tool: int, arg: int) -> ToolCall:
    t = ["read_file", "list_dir", "search_text", "git_status", "run_tests"][tool % 5]
    if t == "read_file":
        args: dict[str, Any] = {"path": PATHS[arg % len(PATHS)]}
    elif t == "list_dir":
        args = {"path": DIRS[arg % len(DIRS)] or "."}
    elif t == "search_text":
        args = {"pattern": "x", "path": DIRS[arg % len(DIRS)] or "."}
    else:
        args = {}
    return ToolCall("lookahead", t, args, BUILTIN_PACKAGE)


def run_tool(call: ToolCall, files: dict[str, bytes], fs: MemoryFileSystem | None) -> ToolResult:
    """The real tools, as pure functions of the file contents (and listings)."""
    r = _run_tool(call, files, fs)
    dur = 2.0 if call.tool == "run_tests" else 0.05
    return ToolResult(
        r.content, r.ok, r.digest, r.nbytes, dur, dur if call.tool == "run_tests" else 0
    )


def _run_tool(call: ToolCall, files: dict[str, bytes], fs: MemoryFileSystem | None) -> ToolResult:
    t, a = call.tool, call.args
    if t == "read_file":
        data = files.get(a["path"])
        return ToolResult.of("ENOENT" if data is None else data.decode(), data is not None)
    if t == "list_dir":
        assert fs is not None
        names = fs.listdir("" if a["path"] == "." else a["path"])
        return ToolResult.of("\n".join(names or []), names is not None)
    if t == "search_text":
        root = "" if a["path"] == "." else a["path"] + "/"
        hits = [
            f"{p}:{i}"
            for p, d in sorted(files.items())
            if p.startswith(root)
            for i, line in enumerate(d.decode().splitlines())
            if a["pattern"] in line
        ]
        return ToolResult.of("\n".join(hits))
    if t == "git_status":
        return ToolResult.of("\n".join(f"{p} {digest(d)[:8]}" for p, d in sorted(files.items())))
    if t == "run_tests":
        body = "".join(f"{p}{d.decode()}" for p, d in sorted(files.items()) if p.endswith(".py"))
        return ToolResult.of(f"tests {digest(body)[:12]}", cpu_s=0.0)
    raise AssertionError(t)


class ScriptedSource:
    def __init__(self) -> None:
        self.next: list[Proposal] = []

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        pass

    def propose(self) -> list[Proposal]:
        out, self.next = self.next, []
        return out


@dataclass
class Job:
    entry_id: int
    call: ToolCall
    copy: dict[str, bytes] | None = None  # E1 sandbox copy
    result: ToolResult | None = None


@dataclass
class World:
    mode: Mode
    clock: VirtualClock = field(default_factory=lambda: VirtualClock(start=0.0, wall_origin=1e6))
    jobs: list[Job] = field(default_factory=list)
    events: list[tuple[str, bool]] = field(default_factory=list)
    served: int = 0
    log: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.fs = MemoryFileSystem(self.clock, granularity_ns=10 * MS)
        for p, c in zip(PATHS[:4], CONTENTS, strict=False):
            self.fs.write(p, c)
        self.clock.advance(1.0)
        cfg = EffectsConfig(mode=self.mode, budgets=Budgets(max_concurrent=3))
        self.source = ScriptedSource()
        self.engine = Engine(
            self.clock,
            Snooper(self.fs, granularity_ns=20 * MS, content_exclude=SANDBOX_EXCLUDE),
            Policy(cfg),
            source=self.source,
            config=EngineConfig(repo_root="/repo"),
        )
        self.engine.lead.observe(1.0)  # one model step already seen, so T_lead > 0

    def truth(self, call: ToolCall) -> ToolResult:
        return run_tool(call, self.fs.files(), self.fs)

    def _copy(self) -> tuple[dict[str, bytes], str]:
        files = self.fs.files()
        tree = MerkleTree()
        for p, d in files.items():
            tree.set(p, digest(d))
        return files, tree.root()

    # -- operations ---------------------------------------------------------------

    def start(self) -> None:
        for e in self.engine.ready():
            copy, root = (None, None)
            if e.call.tool == "run_tests":
                copy, root = self._copy()
            if self.engine.begin(e.id, root):
                self.jobs.append(Job(e.id, e.call, copy))

    def read(self, k: int) -> None:
        live = [j for j in self.jobs if j.result is None]
        if live:
            j = live[k % len(live)]
            files = j.copy if j.copy is not None else self.fs.files()
            j.result = run_tool(j.call, files, self.fs)

    def finish(self, k: int) -> None:
        if not self.jobs:
            return
        j = self.jobs.pop(k % len(self.jobs))
        if j.result is None:
            self.read_job(j)
        assert j.result is not None
        self.engine.finish(j.entry_id, j.result)

    def read_job(self, j: Job) -> None:
        files = j.copy if j.copy is not None else self.fs.files()
        j.result = run_tool(j.call, files, self.fs)

    def real_call(self, call: ToolCall, proposals: list[Proposal]) -> None:
        truth = self.truth(call)
        lk = self.engine.on_call(call)
        if lk.outcome is Outcome.WAIT:
            assert lk.entry_id is not None
            e = self.engine.srb.get(lk.entry_id)
            if e is not None and e.state is State.ISSUED:
                copy, root = self._copy() if call.tool == "run_tests" else (None, None)
                if self.engine.begin(e.id, root):
                    self.jobs.append(Job(e.id, e.call, copy))
            j = next((x for x in self.jobs if x.entry_id == lk.entry_id), None)
            if j is not None:
                self.jobs.remove(j)
                if j.result is None:
                    self.read_job(j)
                assert j.result is not None
                self.engine.finish(j.entry_id, j.result)
            lk = self.engine.resolve(lk.entry_id, call)
        for i in lk.cancel:
            self.jobs = [x for x in self.jobs if x.entry_id != i]
        if lk.outcome is Outcome.HIT:
            assert lk.result is not None
            self.log.append(f"served {call.tool} {call.args} via {lk.source}")
            assert lk.result.content == truth.content, (call, lk.result.content, truth.content)
            assert lk.result.ok == truth.ok
            self.served += 1
            self.source.next = proposals
            self.engine.on_result(call, lk.result, executed=False)
        else:
            self.source.next = proposals
            self.engine.on_result(call, truth, executed=True)

    def agent_write(
        self, path: str, content: str, unknown: bool, proposals: list[Proposal]
    ) -> None:
        if unknown:
            call = ToolCall("shell", "run", {"command": f"echo {content} > {path}"})
        else:
            call = ToolCall(
                "fs", "write_file", {"path": path, "content": content},
                "@modelcontextprotocol/server-filesystem",
            )  # fmt: skip
        lk = self.engine.on_call(call)
        for i in lk.cancel:
            self.jobs = [x for x in self.jobs if x.entry_id != i]
        self.fs.write(path, content)
        self.events.append((path, True))
        self.source.next = proposals
        self.engine.on_result(call, ToolResult.of("ok"), executed=True)

    def external(self, kind: int, path: str, content: str) -> None:
        if kind == 0:
            self.fs.write(path, content)
        elif kind == 1:
            self.fs.delete(path)
        else:
            self.fs.write(path, content)
            self.fs.write(path, CONTENTS[0])  # ABA within one tick
        self.events.append((path, kind != 0))

    def deliver(self, k: int, drop: bool) -> None:
        if self.events:
            path, structural = self.events.pop(k % len(self.events))
            if not drop:
                self.engine.on_fs_event(path, structural)


proposal = st.builds(
    lambda t, a, p: (t, a, p),
    st.integers(0, 4),
    st.integers(0, 9),
    st.sampled_from([0.2, 0.5, 0.9]),
)
_call_op = st.tuples(
    st.just("call"), st.integers(0, 4), st.integers(0, 9), st.lists(proposal, max_size=4)
)
# The agent often does what the predictor proposed: call one of the last proposals.
_pred_op = st.tuples(st.just("call_pred"), st.integers(0, 9), st.lists(proposal, max_size=4))
op = st.one_of(
    st.tuples(st.just("tick"), st.sampled_from([1, 3, 9, 10, 25, 200, 1500])),
    _call_op,
    _pred_op,
    _pred_op,
    st.tuples(st.just("start")),
    st.tuples(st.just("finish"), st.integers(0, 9)),
    st.tuples(
        st.just("write"),
        st.integers(0, 4),
        st.integers(0, 5),
        st.booleans(),
        st.lists(proposal, max_size=3),
    ),
    st.tuples(st.just("external"), st.integers(0, 2), st.integers(0, 4), st.integers(0, 5)),
    st.tuples(st.just("deliver"), st.integers(0, 9), st.booleans()),
    st.tuples(st.just("start")),
    st.tuples(st.just("read"), st.integers(0, 9)),
    st.tuples(st.just("finish"), st.integers(0, 9)),
    st.tuples(st.just("end_turn")),
)


def _props(ps: list[tuple[int, int, float]]) -> list[Proposal]:
    return [Proposal(call_for(t, a), p, ("repeat",)) for t, a, p in ps]


def run_ops(mode: Mode, ops: list[tuple[Any, ...]]) -> World:
    w = World(mode)
    last: list[tuple[int, int, float]] = []
    for o in ops:
        kind = o[0]
        if kind in ("call", "write", "call_pred"):
            props = o[-1]
            if kind == "call_pred":
                t, a, _ = last[o[1] % len(last)] if last else (0, 0, 0.0)
                w.real_call(call_for(t, a), _props(props))
                last = props or last
                continue
            last = props or last
        if kind == "tick":
            w.clock.advance(o[1] / 1000)
        elif kind == "call":
            w.real_call(call_for(o[1], o[2]), _props(o[3]))
        elif kind == "write":
            w.agent_write(PATHS[o[1]], CONTENTS[o[2]], o[3], _props(o[4]))
        elif kind == "external":
            w.external(o[1], PATHS[o[2]], CONTENTS[o[3]])
        elif kind == "deliver":
            w.deliver(o[1], o[2])
        elif kind == "start":
            w.start()
        elif kind == "read":
            w.read(o[1])
        elif kind == "finish":
            w.finish(o[1])
        elif kind == "end_turn":
            w.engine.end_turn()
            w.jobs.clear()
    return w


@given(st.lists(op, min_size=20, max_size=80))
def test_no_stale_result_is_ever_served(ops: list[tuple[Any, ...]]) -> None:
    w = run_ops(Mode.ON, ops)
    event(f"served {min(w.served, 3)}+" if w.served >= 3 else f"served {w.served}")


@given(st.lists(op, min_size=20, max_size=80))
def test_shadow_mode_has_no_mismatches(ops: list[tuple[Any, ...]]) -> None:
    w = run_ops(Mode.SHADOW, ops)
    assert w.served == 0
    assert w.engine.metrics.shadow_mismatches == 0


def test_hits_do_happen() -> None:
    """The harness is not vacuous: a scripted interleaving produces every outcome."""
    seq: list[tuple[Any, ...]] = [
        ("call", 0, 0, []),  # a.py: miss (cached)
        ("tick", 1500),  # first model-step gap, so T_lead > 0
        ("call", 0, 0, [(0, 1, 0.9), (4, 0, 0.9)]),  # a.py again: cache hit
        ("tick", 1500),
        ("start",),
        ("finish", 0),
        ("finish", 0),
        ("call", 0, 1, [(1, 0, 0.9)]),  # b.py: SRB hit
        ("call", 4, 0, []),  # run_tests: SRB hit (E1)
        ("tick", 1500),
        ("start",),
        ("call", 1, 0, []),  # list_dir still in flight: partial hit
    ]
    w = run_ops(Mode.ON, seq)
    m = w.engine.metrics
    assert (m.cache_hits, m.hits, m.partial_hits) == (1, 2, 1), w.log
    assert w.served == 4


def test_same_tick_same_size_edit_is_not_served() -> None:
    seq: list[tuple[Any, ...]] = [
        ("call", 0, 0, []),
        ("tick", 1500),
        ("call", 0, 0, [(0, 1, 0.9)]),
        ("tick", 1500),
        ("start",),
        ("read", 0),
        ("external", 0, 1, 0),  # b.py "x2" -> "x1": same size, after the read
        ("finish", 0),
        ("call", 0, 1, []),
    ]
    w = run_ops(Mode.ON, seq)
    assert w.engine.metrics.hits == 0
    assert w.engine.metrics.speculations_started == 1


# The oracle is strong enough: each deliberate break below lets a stale result
# through, and Hypothesis finds it.
_MUTATIONS = {
    "no racy-timestamp rule": ("racy_until", lambda self, s: None),
    "no commit snoop": ("check", lambda self, spec, rec: None),
}


@pytest.mark.parametrize("name", sorted(_MUTATIONS))
def test_oracle_catches_broken_coherence(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    attr, fake = _MUTATIONS[name]
    monkeypatch.setattr(Snooper, attr, fake)

    def stale(ops: list[tuple[Any, ...]]) -> bool:
        try:
            run_ops(Mode.ON, ops)
        except AssertionError:
            return True
        return False

    find(
        st.lists(op, min_size=20, max_size=80),
        stale,
        settings=settings(max_examples=20_000, database=None, deadline=None,
                          suppress_health_check=list(HealthCheck), phases=[Phase.generate]),
    )  # fmt: skip
