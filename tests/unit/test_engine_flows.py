"""Engine flows not reached by the property test's mix (PRD 9.1, 9.2, 9.5)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lookahead.clock import VirtualClock
from lookahead.effects.config import Budgets, EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.engine.buffer import State
from lookahead.engine.coherence import Snooper
from lookahead.engine.engine import Engine, EngineConfig, Outcome, make_cache
from lookahead.engine.fsview import MemoryFileSystem
from lookahead.engine.sandbox import git_ignored_dirs, git_lister, link_stamp_dirs
from lookahead.engine.types import BUILTIN_PACKAGE, Proposal, ToolCall, ToolResult
from lookahead.ltf.schema import Effect


def B(tool: str, **a: object) -> ToolCall:
    return ToolCall("lookahead", tool, dict(a), BUILTIN_PACKAGE)


GH = "github-mcp-server"


class Src:
    def __init__(self) -> None:
        self.next: list[Proposal] = []
        self.seen = 0

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        self.seen += 1

    def propose(self) -> list[Proposal]:
        out, self.next = self.next, []
        return out


def setup(
    mode: Mode = Mode.ON, **cfg: object
) -> tuple[Engine, Src, MemoryFileSystem, VirtualClock]:
    clock = VirtualClock(wall_origin=1e6)
    fs = MemoryFileSystem(clock)
    for p in ("a", "b", "c"):
        fs.write(p, p * 3)
    clock.advance(5)
    src = Src()
    ec = EffectsConfig(mode=mode, **cfg)  # type: ignore[arg-type]
    eng = Engine(clock, Snooper(fs, granularity_ns=20_000_000), Policy(ec), source=src,
                 config=EngineConfig(repo_root="/r"))  # fmt: skip
    eng.lead.observe(5.0)
    return eng, src, fs, clock


def run_spec(eng: Engine, fs: MemoryFileSystem) -> None:
    for e in eng.ready():
        if eng.begin(e.id):
            data = fs.read_bytes(e.call.args["path"])
            eng.finish(e.id, ToolResult.of(data.decode() if data else "", data is not None))


def warm(eng: Engine, src: Src, fs: MemoryFileSystem, *paths: str) -> None:
    src.next = [Proposal(B("read_file", path=p), 0.9) for p in paths]
    eng.on_call(B("list_dir", path="."))
    eng.on_result(B("list_dir", path="."), ToolResult.of("a\nb\nc"))
    run_spec(eng, fs)


def test_full_flush_on_unknown_write() -> None:
    eng, src, fs, _ = setup()
    warm(eng, src, fs, "a")
    assert len(eng.srb.in_state(State.DONE)) == 1
    w = ToolCall("shell", "run", {"command": "rm -rf a"})
    assert eng.on_call(w).outcome is Outcome.MISS
    eng.on_result(w, ToolResult.of("ok"))
    assert len(eng.srb) == 0
    assert eng.metrics.squashes["fence"] == 1


def test_known_write_fences_only_its_paths() -> None:
    eng, src, fs, _ = setup()
    warm(eng, src, fs, "a", "b")
    w = ToolCall("fs", "write_file", {"path": "a", "content": "z"}, "mcp-server-filesystem")
    eng.on_call(w)
    eng.on_result(w, ToolResult.of("ok"))
    assert [e.call.args["path"] for e in eng.srb] == ["b"]


def test_shadow_compares_cached_reads_and_never_serves() -> None:
    eng, _src, _fs, clock = setup(Mode.SHADOW)
    call = B("read_file", path="a")
    eng.on_call(call)
    eng.on_result(call, ToolResult.of("aaa"))  # cached with its pre-stamp
    clock.advance(1)
    assert eng.on_call(call).outcome is Outcome.MISS
    eng.on_result(call, ToolResult.of("aaa"))
    assert eng.metrics.shadow_compared == 1
    assert eng.metrics.shadow_mismatches == 0
    eng.on_call(call)
    eng.on_result(call, ToolResult.of("different"))  # an inconsistent tool is caught
    assert eng.metrics.shadow_mismatches == 1


def test_mode_off_speculates_nothing() -> None:
    eng, src, fs, _ = setup(Mode.OFF)
    warm(eng, src, fs, "a")
    assert eng.metrics.speculations_issued == 0


def test_budget_and_policy_refusals() -> None:
    eng, src, _fs, _ = setup(budgets=Budgets(max_concurrent=1))
    src.next = [Proposal(B("read_file", path=p), 0.9) for p in ("a", "b")]
    src.next.append(Proposal(ToolCall("x", "unknown"), 0.9))
    src.next.append(Proposal(B("read_file", path=".env"), 0.9))
    eng.on_call(B("list_dir"))
    eng.on_result(B("list_dir"), ToolResult.of(""))
    assert eng.metrics.speculations_issued == 1  # one slot
    assert eng.metrics.refused["UNKNOWN"] == 1
    assert eng.metrics.refused["secret"] == 1


def test_partial_hit_and_failed_partial() -> None:
    eng, src, fs, _ = setup()
    src.next = [Proposal(B("read_file", path="a"), 0.9)]
    eng.on_call(B("list_dir"))
    eng.on_result(B("list_dir"), ToolResult.of(""))
    (e,) = eng.ready()
    assert eng.begin(e.id)
    lk = eng.on_call(B("read_file", path="a"))
    assert lk.outcome is Outcome.WAIT
    eng.finish(e.id, ToolResult.of("aaa"))
    assert eng.resolve(e.id, B("read_file", path="a")).outcome is Outcome.HIT
    assert eng.metrics.partial_hits == 1
    # In-flight, then the file changes: the partial hit is refused.
    src.next = [Proposal(B("read_file", path="b"), 0.9)]
    eng.on_result(B("read_file", path="a"), ToolResult.of("aaa"), executed=False)
    (e2,) = eng.ready()
    assert eng.begin(e2.id)
    assert eng.on_call(B("read_file", path="b")).outcome is Outcome.WAIT
    eng.finish(e2.id, ToolResult.of("bbb"))
    fs.write("b", "xyz")
    assert eng.resolve(e2.id, B("read_file", path="b")).outcome is Outcome.MISS


def test_errors_timeouts_ttl_turn_end_and_cancel() -> None:
    eng, src, fs, clock = setup()
    src.next = [Proposal(B("read_file", path=p), 0.9) for p in ("a", "b")]
    eng.on_call(B("list_dir"))
    eng.on_result(B("list_dir"), ToolResult.of(""))
    e1, e2 = eng.ready()
    assert eng.begin(e1.id)
    assert eng.begin(e2.id)
    assert eng.finish(e1.id, ToolResult.of("ENOENT", ok=False))  # a failed result is a result
    eng.fail(e1.id, "error:Crash")
    clock.advance(11)
    assert eng.timed_out() == [e2.id]
    assert not eng.finish(e2.id, ToolResult.of("late"))
    assert eng.metrics.squashes["error"] == 1
    assert eng.metrics.squashes["timeout"] == 1
    # E2 results expire after 30 s.
    gh = EffectsConfig(mode=Mode.ON, allow_hosts=frozenset({"api.github.com"}))
    eng.policy.config = gh
    call = ToolCall("gh", "get_me", {}, GH)
    src.next = [Proposal(call, 0.9)]
    eng.on_call(B("list_dir"))
    eng.on_result(B("list_dir"), ToolResult.of(""))
    (e3,) = eng.ready()
    assert eng.begin(e3.id)
    assert eng.finish(e3.id, ToolResult.of("me"))
    clock.advance(31)
    assert eng.on_call(call).outcome is Outcome.MISS
    assert eng.metrics.squashes["ttl"] == 1
    eng.on_result(call, ToolResult.of("me", duration_s=0.5))
    # Turn end squashes everything; fail() handles every state.
    warm(eng, src, fs, "c")
    eng.end_turn()
    assert len(eng.srb) == 0
    eng.fail(999, "nothing")
    # A real call on a full upstream cancels its speculative job.
    eng.scheduler.configure("gh", limit=1)
    src.next = [Proposal(ToolCall("gh", "get_me", {}, GH), 0.9)]
    eng.on_result(B("list_dir"), ToolResult.of(""), executed=False)
    (e4,) = eng.ready()
    assert eng.begin(e4.id)
    lk = eng.on_call(ToolCall("gh", "list_issues", {}, GH))
    assert lk.cancel == (e4.id,)
    assert eng.metrics.squashes["contention"] == 1


def test_racy_deferral_then_start() -> None:
    eng, src, fs, clock = setup()
    fs.write("a", "new")  # just written: racy
    src.next = [Proposal(B("read_file", path="a"), 0.9)]
    eng.on_call(B("list_dir"))
    eng.on_result(B("list_dir"), ToolResult.of(""))
    (e,) = eng.ready()
    assert not eng.begin(e.id)
    assert eng.ready() == []  # not before the racy window has passed
    clock.advance(0.05)
    (again,) = eng.ready()
    assert eng.begin(again.id)
    assert eng.metrics.squashes["deferred_racy"] == 1


def test_watcher_event_squashes_done_entries() -> None:
    eng, src, fs, _ = setup()
    warm(eng, src, fs, "a", "b")
    eng.on_fs_event("a")
    assert [e.call.args["path"] for e in eng.srb] == ["b"]
    assert eng.metrics.squashes["watcher"] == 1


def test_make_cache() -> None:
    for k in ("arc", "lru", "lfu"):
        assert make_cache(k, 10).capacity == 10
    with pytest.raises(ValueError, match="unknown cache"):
        make_cache("fifo", 10)


@pytest.mark.skipif(sys.platform.startswith("win") or not shutil.which("git"), reason="git")
def test_git_helpers(tmp_path: Path) -> None:
    assert git_lister(tmp_path) is None
    assert git_ignored_dirs(tmp_path) is None
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    (tmp_path / ".gitignore").write_text(".venv/\nbuild/\n")
    (tmp_path / "a.py").write_text("x")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "o").write_text("o")
    sp = tmp_path / ".venv" / "lib" / "python3.11" / "site-packages"
    sp.mkdir(parents=True)
    (tmp_path / ".venv" / "bin").mkdir()
    lister, ignored = git_lister(tmp_path), git_ignored_dirs(tmp_path)
    assert lister is not None
    assert ignored is not None
    assert lister() == [".gitignore", "a.py"]
    assert ignored() == frozenset({".venv", "build"})
    assert link_stamp_dirs(tmp_path) == (
        ".venv", ".venv/bin", ".venv/lib", ".venv/lib/python3.11/site-packages",
    )  # fmt: skip
    # The engine re-reads the ignore list when a .gitignore changes.
    clock = VirtualClock()
    eng = Engine(clock, Snooper(MemoryFileSystem(clock)), Policy(),
                 config=EngineConfig(ignored_dirs=ignored))  # fmt: skip
    assert {".venv", "build"} <= eng.tree_exclude
    (tmp_path / ".gitignore").write_text(".venv/\n")
    eng.on_fs_event(".gitignore")
    assert "build" not in eng.tree_exclude
    assert Effect.LOCAL_READ  # keep import used
