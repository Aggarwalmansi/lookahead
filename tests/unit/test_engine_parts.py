"""EV gate, knapsack selection, scheduler, caches, Merkle tree, coherence (PRD 9)."""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.clock import VirtualClock
from lookahead.effects.classify import Classifier, ServerRef
from lookahead.engine.arc import ARCCache, LFUCache, LRUCache
from lookahead.engine.coherence import Generations, ReadSpec, Snooper, union
from lookahead.engine.ev_gate import (
    Candidate,
    Context,
    Costs,
    LatencyModel,
    LeadModel,
    admit,
    expected_value,
)
from lookahead.engine.executor import LocalTools, normalize_test_output
from lookahead.engine.fsview import MemoryFileSystem, OsFileSystem, excluded
from lookahead.engine.merkle import MerkleTree
from lookahead.engine.metrics import Metrics
from lookahead.engine.readsets import read_spec, rel, write_paths
from lookahead.engine.sandbox import Sandbox, content_exclude, git_lister
from lookahead.engine.scheduler import Job, Scheduler, TokenBucket
from lookahead.engine.select import Budget, Item, feasible, select
from lookahead.engine.types import BUILTIN_PACKAGE, ToolCall, ToolResult
from lookahead.ltf.schema import Effect

E0, E1 = Effect.LOCAL_READ, Effect.HERMETIC_COMPUTE

# -- EV gate -------------------------------------------------------------------------


def test_ev_formula() -> None:
    costs = Costs()
    c = Candidate("k", "lk", E0, p=0.5, cpu_s=2.0)
    v = expected_value(c, latency_s=10.0, ctx=Context(t_lead_s=4.0), costs=costs)
    gain = 0.5 * (1000 / 3600) * 4.0  # min(L, T_lead) = 4
    waste = 1.0 * 0.5 * 2.0 * 1e-4
    assert v.gain == pytest.approx(gain)
    assert v.waste == pytest.approx(waste)
    assert v.ev == pytest.approx(gain - waste)
    assert admit(v)
    # No lead time: nothing can be hidden, so nothing is worth doing.
    assert not admit(expected_value(c, 10.0, Context(t_lead_s=0.0), costs))
    # Contention penalty.
    busy = expected_value(c, 10.0, Context(4.0, cpu_busy=0.9), costs)
    assert busy.contend == costs.contention_penalty_inr
    full = expected_value(c, 10.0, Context(4.0, upstream_full=frozenset({"local"})), costs)
    assert full.ev < v.ev
    risky = expected_value(c, 10.0, Context(4.0), Costs(risk_aversion=1000.0))
    assert risky.waste == pytest.approx(1000 * waste)


def test_latency_and_lead_models() -> None:
    lm = LatencyModel(alpha=0.5)
    costs = Costs()
    assert lm.predict("x", E0, costs) == costs.prior_latency_s[E0]
    assert lm.predict("x", Effect.NET_READ_TRUSTED, costs) == costs.default_prior_latency_s
    lm.observe("x", 1.0)
    lm.observe("x", 3.0)
    assert lm.predict("x", E0, costs) == pytest.approx(2.0)
    for s in [1.0] * 9 + [30.0]:
        lm.observe("t", s)
    assert lm.predict("t", E1, costs) == 30.0  # p90 dominates the EWMA for E1
    ld = LeadModel(window=3)
    assert ld.predict() == 0.0
    for g in (5.0, 1.0, 3.0, 100.0):
        ld.observe(g)
    assert ld.predict() == 3.0
    ld.observe(-1)
    assert ld.predict() == 3.0


# -- knapsack ------------------------------------------------------------------------

items_st = st.lists(
    st.builds(
        Item,
        key=st.uuids().map(str),
        ev=st.floats(-1, 5, allow_nan=False),
        cpu_s=st.floats(0, 20, allow_nan=False),
        upstream=st.sampled_from(["local", "gh"]),
    ),
    max_size=8,
)
budget_st = st.builds(
    Budget,
    slots=st.integers(0, 4),
    cpu_s=st.floats(0, 40, allow_nan=False),
    tokens=st.sampled_from([{}, {"gh": 1.0}, {"gh": 0.0}]),
)


@given(items_st, budget_st)
def test_select_matches_brute_force(items: list[Item], b: Budget) -> None:
    got = select(items, b)
    assert feasible(got, b)
    assert all(i.ev > 0 for i in got)
    best = 0.0
    pos = [i for i in items if i.ev > 0]
    for r in range(len(pos) + 1):
        for combo in itertools.combinations(pos, r):
            if feasible(combo, b):
                best = max(best, sum(i.ev for i in combo))
    assert sum(i.ev for i in got) == pytest.approx(best)


def test_select_greedy_beyond_exact_limit() -> None:
    items = [Item(str(i), ev=float(i), cpu_s=1.0) for i in range(1, 21)]
    got = select(items, Budget(slots=3, cpu_s=100, tokens={}))
    assert [i.ev for i in got] == [20.0, 19.0, 18.0]
    assert select(items, Budget(slots=0, cpu_s=100, tokens={})) == []


# -- scheduler ------------------------------------------------------------------------


def test_scheduler_priority_aging_limits_and_cancel() -> None:
    clock = VirtualClock()
    s = Scheduler(clock, aging_per_s=1.0)
    s.configure("gh", limit=1)
    s.submit(Job(1, ev=0.5))
    clock.advance(10)  # job 1 has aged
    s.submit(Job(2, ev=5.0))
    s.submit(Job(3, ev=9.0, upstream="gh"))
    s.submit(Job(4, ev=1.0, upstream="gh"))
    s.submit(Job(5, ev=100.0, not_before=50.0))
    got = [j.id for j in s.next_jobs(max_running=10)]
    assert got == [1, 3, 2]  # 1 aged past 2 and 3; 4 waits for gh; 5 is deferred
    assert s.running == 3
    assert s.real_started("gh") == [3]  # the real call takes the upstream's only slot
    s.real_finished("gh")
    clock.advance(41)
    assert [j.id for j in s.next_jobs(10)] == [5, 4]
    s.finished(5)
    s.drop(4)
    assert s.running == 2


def test_token_bucket_reserves_for_real_calls() -> None:
    clock = VirtualClock()
    b = TokenBucket(rate_per_s=1.0, burst=10, clock=clock, spec_fraction=0.2)
    assert b.take(real=False)
    assert b.take(real=False)
    assert not b.take(real=False)  # speculation may use only 20% of the bucket
    assert all(b.take(real=True) for _ in range(8))
    assert not b.take(real=True)
    clock.advance(10)
    assert b.available(real=True) == 10


# -- caches ---------------------------------------------------------------------------

ops_st = st.lists(
    st.tuples(st.sampled_from(["get", "put", "del"]), st.integers(0, 12), st.integers(1, 40)),
    max_size=200,
)


@pytest.mark.parametrize("cls", [ARCCache, LRUCache, LFUCache])
@given(ops=ops_st)
def test_cache_bounds_and_consistency(cls: type, ops: list[tuple[str, int, int]]) -> None:
    c = cls(100)
    model: dict[str, str] = {}
    for op, k, n in ops:
        key = f"k{k}"
        if op == "put":
            c.put(key, f"v{k}-{n}", n)
            model[key] = f"v{k}-{n}"
        elif op == "del":
            c.discard(key)
            model.pop(key, None)
        else:
            got = c.get(key)
            assert got is None or got == model.get(key)
        assert c.nbytes <= 100
    c.clear()
    assert c.nbytes == 0
    assert c.get("k1") is None


def test_arc_resists_scans_better_than_lru() -> None:
    """A hot set re-read between one-off scans: ARC keeps the hot set."""
    arc, lru = ARCCache[int](10), LRUCache[int](10)
    hits = {"arc": 0, "lru": 0}
    scan = 1000
    for _ in range(50):
        for k in range(4):  # hot set, read twice
            for name, cache in (("arc", arc), ("lru", lru)):
                for _rep in range(2):
                    if cache.get(f"h{k}") is not None:
                        hits[name] += 1
                    else:
                        cache.put(f"h{k}", k, 1)
        for _ in range(8):  # scan of new keys
            scan += 1
            for cache in (arc, lru):
                if cache.get(f"s{scan}") is None:
                    cache.put(f"s{scan}", scan, 1)
    assert hits["arc"] > hits["lru"]


def test_oversize_items_are_not_cached() -> None:
    for cls in (ARCCache, LRUCache, LFUCache):
        c = cls(10)
        c.put("big", 1, 11)
        assert c.get("big") is None


# -- Merkle tree -----------------------------------------------------------------------

leaf_ops = st.lists(
    st.tuples(st.sampled_from(["a", "a/b", "a/c", "d/e/f", "d/g", "h"]),
              st.one_of(st.none(), st.sampled_from(["1", "2", "3"]))),
    max_size=30,
)  # fmt: skip


@given(leaf_ops)
def test_merkle_incremental_equals_rebuilt(ops: list[tuple[str, str | None]]) -> None:
    t = MerkleTree()
    model: dict[str, str] = {}
    for path, val in ops:
        conflict = any(p.startswith(path + "/") or path.startswith(p + "/") for p in model)
        if val is None:
            t.remove(path)
            model.pop(path, None)
        elif not conflict:
            t.set(path, val)
            model[path] = val
        t.root()
    fresh = MerkleTree()
    for p in sorted(model, reverse=True):
        fresh.set(p, model[p])
    assert t.root() == fresh.root()
    assert t.leaves() == model
    assert len(t) == len(model)


def test_merkle_rejects_dir_as_leaf() -> None:
    t = MerkleTree()
    t.set("a/b", "1")
    with pytest.raises(ValueError, match="leaf"):
        t.set("a", "2")


# -- coherence -------------------------------------------------------------------------


def test_racy_rule_and_snoop() -> None:
    clock = VirtualClock(wall_origin=1000.0)
    fs = MemoryFileSystem(clock, granularity_ns=10_000_000)
    fs.write("a", "x1")
    sn = Snooper(fs, granularity_ns=20_000_000)
    spec = ReadSpec(files=("a",))
    st0 = sn.stamp(spec)
    assert sn.racy_until(st0) is not None  # just written
    clock.advance(0.05)
    st1 = sn.stamp(spec)
    assert sn.racy_until(st1) is None
    fs.write("a", "x2")  # same size, new tick
    assert sn.check(spec, st1) == "f:a"
    sn.gens.bump("a")
    clock.advance(0.05)
    st2 = sn.stamp(spec)
    sn.gens.bump("a")  # a watcher event alone also invalidates
    assert sn.check(spec, st2) == "f:a"


def test_dir_tree_and_content_stamps() -> None:
    clock = VirtualClock(wall_origin=1000.0)
    fs = MemoryFileSystem(clock)
    fs.write("src/a.py", "1")
    fs.write(".git/objects/x", "obj")
    sn = Snooper(fs, granularity_ns=1)
    d, t, c = ReadSpec(dirs=("src",)), ReadSpec(trees=("",)), ReadSpec(content="")
    sd, stt, sc = sn.stamp(d), sn.stamp(t), sn.stamp(c)
    clock.advance(1)
    fs.write(".git/objects/y", "obj")  # ignored by tree stamps
    assert sn.check(t, stt) is None
    fs.write("src/a.py", "2")
    assert sn.check(d, sd) is None  # a listing does not change on edits
    assert sn.check(t, stt) == "t:"
    assert sn.check(c, sc) == "c:"
    fs.write("src/b.py", "3")
    assert sn.check(d, sd) == "d:src"
    assert sn.racy_until(sc) is None  # content stamps are never racy


def test_read_spec_touches_union_and_generations() -> None:
    s = ReadSpec(files=("a.py",), dirs=("src",), trees=("lib",))
    assert s.touches("a.py")
    assert s.touches("src/x")
    assert s.touches("lib/q/r")
    assert not s.touches("b.py")
    assert not s.touches("srcx/y")
    assert ReadSpec(content="").touches("anything")
    assert ReadSpec().empty
    assert not s.empty
    u = union([s, ReadSpec(files=("b",), trees=("lib",))])
    assert u.files == ("a.py", "b")
    assert u.trees == ("lib",)
    g = Generations()
    g.bump("a/b/c", structural=True)
    assert (g.path["a/b/c"], g.listing["a/b"], g.subtree["a"], g.subtree[""]) == (1, 1, 1, 1)


def test_excluded_semantics() -> None:
    ex = frozenset({".git/objects", "__pycache__"})
    assert excluded(".git/objects", ex)
    assert not excluded("x/.git/objects", ex)
    assert excluded("pkg/sub/__pycache__", ex)
    assert not excluded("anything", frozenset())


# -- read-sets -------------------------------------------------------------------------


def _B(tool: str, **a: object) -> ToolCall:
    return ToolCall("lookahead", tool, dict(a), BUILTIN_PACKAGE)


def test_read_and_write_sets() -> None:
    clf = Classifier()
    root = "/repo"

    def spec(call: ToolCall) -> ReadSpec | None:
        return read_spec(
            call, clf.mcp(ServerRef(call.server, call.package), call.tool, call.args), root
        )

    assert spec(_B("read_file", path="/repo/a.py")) == ReadSpec(files=("a.py",))
    assert spec(_B("read_file", path="../etc/passwd")) is None
    assert spec(_B("read_file", path="/etc/passwd")) is None
    assert spec(_B("list_dir")) == ReadSpec(dirs=("",))
    s = spec(_B("search_text", pattern="x", path="src"))
    assert s is not None
    assert s.trees == ("src",)
    s = spec(_B("git_status"))
    assert s is not None
    assert s.trees == ("",)
    s = spec(_B("run_tests"))
    assert s is not None
    assert s.content == ""
    fs_read = ToolCall("fs", "read_text_file", {"path": "x/y"}, "mcp-server-filesystem")
    assert spec(fs_read) == ReadSpec(files=("x/y",))
    bash = clf.builtin("claude-code", "Bash", {"command": "git status"})
    assert read_spec(ToolCall("x", "Bash", {"command": "git status"}), bash, root) == ReadSpec(
        trees=("",)
    )
    w = ToolCall("fs", "write_file", {"path": "a.py"}, "mcp-server-filesystem")
    cw = clf.mcp(ServerRef("fs", "mcp-server-filesystem"), "write_file", w.args)
    assert write_paths(w, cw, root) == ["a.py"]
    unk = ToolCall("x", "do", {})
    assert write_paths(unk, clf.mcp(ServerRef("x"), "do", {}), root) is None
    assert rel("/repo", root) == ""
    assert rel(".", root) == ""
    assert rel(3, root) is None


# -- types, metrics, executor ----------------------------------------------------------


def test_tool_result_and_metrics() -> None:
    r = ToolResult.of("abc", True, 1.0, 0.5)
    assert r.nbytes == 3
    assert r.digest
    assert ToolResult.of("abc").digest != ToolResult.of("abc", ok=False).digest
    m = Metrics(eligible_calls=4, hits=1, speculations_done=2, useful=1)
    j = m.to_json()
    assert j["coverage"] == 0.25
    assert j["accuracy"] == 0.5
    assert Metrics().accuracy == 0.0
    assert Metrics().coverage == 0.0
    assert _B("read_file").upstream == "local"
    assert ToolCall("gh", "x").upstream == "gh"


def test_normalize_test_output() -> None:
    a = "1 passed in 0.03s\nUsing --randomly-seed=123\nrootdir: /tmp/lookahead-sbx-abc/x"
    b = "1 passed in 1.20s\nUsing --randomly-seed=999\nrootdir: /tmp/lookahead-sbx-xyz/x"
    assert normalize_test_output(a) == normalize_test_output(b)
    assert normalize_test_output("1 passed") != normalize_test_output("1 failed")


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX")
def test_local_tools(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("one\ntwo\nthree\n")
    for rg in (None, ""):
        tools = LocalTools(tmp_path, test_command="true", rg=rg)
        r = tools.run(_B("read_file", path="src/a.py", offset=1, limit=1))
        assert (r.content, r.ok) == ("two\n", True)
        assert not tools.run(_B("read_file", path="nope")).ok
        assert not tools.run(_B("read_file", path="/etc/passwd")).ok
        assert tools.run(_B("list_dir", path=".")).content == "src/"
        assert not tools.run(_B("list_dir", path="missing")).ok
        s = tools.run(_B("search_text", pattern="tw", path="."))
        assert "src/a.py:2" in s.content
        assert tools.run(_B("run_tests")).ok
        assert not tools.run(_B("run_tests", command="false")).ok
    with pytest.raises(ValueError, match="built-in"):
        tools.run(ToolCall("gh", "x"))
    with pytest.raises(ValueError, match="unknown"):
        tools.run(_B("nope"))


# -- sandbox ----------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX")
def test_sandbox_output_paths_read_as_in_the_repo(tmp_path: Path) -> None:
    """Day 12: pytest printed the symlinked .venv as ../../work/<task>/repo/.venv."""
    repo = tmp_path / "work" / "t" / "repo"
    (repo / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / "sbx").mkdir()
    sb = Sandbox(repo, base=tmp_path / "sbx", granularity_ns=1)
    try:
        sb.sync()
        script = (
            "import os; p = os.path.realpath('.venv/lib'); "
            "print(os.path.relpath(p)); print(p); "
            "os.chdir('.venv'); print(os.path.relpath(p))"
        )
        sys_py = sys.executable
        r = sb.run(f'{sys_py} -c "{script}"')
        assert r.output.split() == [".venv/lib", str(repo / ".venv" / "lib"), "lib"]
        # What a real run in the repo prints.
        real = os.popen(f'cd {repo} && {sys_py} -c "{script}"').read()
        assert r.output == real
    finally:
        sb.close()


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX")
def test_sandbox_sync_drift_and_links(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "a.py").write_text("A")
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / "link.txt").symlink_to("pkg/a.py")
    sb = Sandbox(repo, base=tmp_path, granularity_ns=1)
    try:
        r1 = sb.sync()
        assert (sb.root / "pkg" / "a.py").read_text() == "A"
        assert (sb.root / ".venv").is_symlink()
        assert (sb.root / "link.txt").is_symlink()
        idx = Snooper(OsFileSystem(repo), granularity_ns=1, content_exclude=content_exclude())
        assert idx.content_root("") == r1.content_root
        r2 = sb.sync()
        assert r2.copied == 0
        assert r2.content_root == r1.content_root
        # A run that modifies its copy or creates files is undone on the next sync.
        (sb.root / "pkg" / "a.py").write_text("Z")
        (sb.root / "out.txt").write_text("junk")
        r3 = sb.sync()
        assert (sb.root / "pkg" / "a.py").read_text() == "A"
        assert not (sb.root / "out.txt").exists()
        assert r3.removed == 1
        assert r3.content_root == r1.content_root
        (repo / "pkg" / "a.py").write_text("B")
        os.remove(repo / "link.txt")
        r4 = sb.sync()
        assert r4.content_root != r1.content_root
        assert (sb.root / "pkg" / "a.py").read_text() == "B"
        assert not (sb.root / "link.txt").exists()
        run = sb.run("echo $PYTHONDONTWRITEBYTECODE $UV_NO_SYNC; pwd")
        assert run.exit_code == 0
        assert run.output.splitlines()[0] == "1 1"
        assert str(sb.root) not in run.output  # paths rewritten to the repo
        slow = sb.run("sleep 5", timeout_s=0.2)
        assert slow.exit_code is None
    finally:
        sb.close()
    assert not sb.root.exists()


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX")
def test_sandbox_refuses_cwd_through_links(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg" / "sub").mkdir(parents=True)
    (repo / "pkg" / "sub" / "a.py").write_text("A")
    (repo / "back").symlink_to(repo / "pkg", target_is_directory=True)  # leads into the repo
    (repo / "node_modules").mkdir()
    sb = Sandbox(repo, base=tmp_path, granularity_ns=1)
    try:
        sb.sync()
        assert sb.allows_cwd("")
        assert sb.allows_cwd("pkg/sub")
        for bad in ("back", "back/sub", "node_modules", "pkg/sub/a.py", "missing"):
            assert not sb.allows_cwd(bad), bad
    finally:
        sb.close()


def _git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-q", str(repo)], check=True)


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX")
@pytest.mark.parametrize("git", [True, False])
def test_incomplete_copy_is_refused_and_never_matches(tmp_path: Path, git: bool) -> None:
    """ADR 0034: whatever the copy lacks blocks the run, and blocks serving if it comes later."""
    repo = tmp_path / "repo"
    (repo / "web").mkdir(parents=True)
    (repo / "web" / "a.py").write_text("A")
    (repo / ".gitignore").write_text("*.gen\nnode_modules\n.venv\n__pycache__\n.coverage\n")
    (repo / ".venv").mkdir()
    if git:
        _git_repo(repo)
    lister = git_lister(repo) if git else None
    sb = Sandbox(repo, base=tmp_path, granularity_ns=1, lister=lister)
    sn = Snooper(OsFileSystem(repo), granularity_ns=1, content_exclude=content_exclude(),
                 content_lister=lister)  # fmt: skip
    try:
        ok = sb.sync()
        assert ok.uncopied is None
        assert sn.content_root("") == ok.content_root
        # Caches do not matter.
        (repo / "web" / "__pycache__").mkdir()
        (repo / "web" / "__pycache__" / "a.pyc").write_text("x")
        if git:  # ignored; without git it is copied like any other file
            (repo / ".coverage").write_text("x")
        assert sb.sync().uncopied is None
        assert sn.content_root("") == ok.content_root

        def nested(p: Path) -> None:
            p.mkdir()
            (p / "dep.js").write_text("x")

        def submodule(p: Path) -> None:
            p.mkdir()
            (p / "s.py").write_text("x")
            _git_repo(p)

        cases: list[tuple[str, Callable[[Path], object], str]] = [
            ("web/node_modules", nested, "web/node_modules/dep.js"),
            ("web/.venv", nested, "web/.venv/dep.js"),
            ("web/empty", lambda p: p.mkdir(), "web/empty/"),
            ("web/fifo", os.mkfifo, "web/fifo"),
        ]
        if git:
            cases += [
                ("web/v.gen", lambda p: p.write_text("x"), "web/v.gen"),
                ("sub", submodule, "sub/"),
            ]
        for name, make, expect in cases:
            p = repo / name
            make(p)
            r = sb.sync()
            assert r.uncopied is not None, name
            assert r.uncopied.startswith(expect), name
            assert sn.content_root("") != ok.content_root, name  # so it is not served either
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            assert sb.sync().uncopied is None, name
            assert sn.content_root("") == ok.content_root, name
    finally:
        sb.close()


def test_sandbox_root_is_absolute_under_a_relative_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "sbx").mkdir()
    monkeypatch.chdir(tmp_path)
    sb = Sandbox(repo, base=Path("sbx"))
    try:
        assert sb.root.is_absolute()
        assert sb.rewrite(f"{sb.root}/src/a.py") == f"{repo.resolve()}/src/a.py"
    finally:
        sb.close()
