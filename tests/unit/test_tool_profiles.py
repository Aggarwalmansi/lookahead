"""Tool latency profiles and repeat-call analysis (PRD 6.3)."""

from __future__ import annotations

import math
import random

import pytest

from lookahead.ltf.canonical import args_key
from lookahead.ltf.schema import CanonicalTool as T
from lookahead.ltf.schema import (
    Effect,
    LLMCall,
    Session,
    Source,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)
from lookahead.profile.repeats import invalidates, repeat_reads, runs_after_edits
from lookahead.profile.tools import (
    duration,
    fit_lognormal,
    ks_statistic,
    lognormal_cdf,
    quantile,
    tool_profiles,
)


def tc(
    cid: str,
    tool: T,
    path: str | None = "a.py",
    *,
    step: int = 0,
    dur: float | None = 1.0,
    status: ToolStatus = ToolStatus.OK,
    out: int = 10,
    command: str | None = None,
) -> ToolCall:
    args: dict[str, object] = {}
    if path is not None:
        args["path"] = path
    if command is not None:
        args["command"] = command
    start = float(step * 10)
    return ToolCall(
        call_id=cid,
        step_idx=step,
        tool_raw=tool.value,
        tool=tool,
        args_canonical=args,  # type: ignore[arg-type]
        args_key=args_key(tool.value, args),  # type: ignore[arg-type]
        effect=Effect.UNKNOWN,
        t_start=start,
        t_end=None if dur is None else start + dur,
        status=status,
        output_bytes=out,
    )


def sess(calls: list[ToolCall], llm_s: float = 2.0) -> Session:
    steps: dict[int, list[ToolCall]] = {}
    for c in calls:
        steps.setdefault(c.step_idx, []).append(c)
    n = max(steps) + 1 if steps else 0
    return Session(
        session_id="t",
        source=Source.SIMULATED,
        agent="test",
        repo_id="r",
        timing_quality=TimingQuality.EXACT,
        steps=[
            Step(
                step_idx=i,
                llm_call=LLMCall(step_idx=i, t_request=i * 10 - llm_s, t_end=i * 10),
                tool_calls=steps.get(i, []),
            )
            for i in range(n)
        ],
    )


def test_quantile_linear() -> None:
    xs = [1.0, 2.0, 3.0, 4.0]
    assert quantile(xs, 0.5) == 2.5
    assert quantile(xs, 0.0) == 1.0
    assert quantile(xs, 1.0) == 4.0
    assert quantile([7.0], 0.9) == 7.0
    with pytest.raises(ValueError, match="empty"):
        quantile([], 0.5)


def test_lognormal_fit_recovers_parameters() -> None:
    rng = random.Random(0)
    xs = [rng.lognormvariate(1.0, 0.5) for _ in range(4000)]
    fit = fit_lognormal(xs)
    assert fit is not None
    assert fit.mu == pytest.approx(1.0, abs=0.05)
    assert fit.sigma == pytest.approx(0.5, abs=0.05)
    assert fit.ks_d < 0.03  # good fit
    assert fit.n == 4000


def test_lognormal_fit_detects_bad_fit_and_degenerate() -> None:
    bimodal = [0.01] * 500 + [100.0] * 500
    fit = fit_lognormal(bimodal)
    assert fit is not None
    assert fit.ks_d > 0.2
    assert fit_lognormal([1.0]) is None
    assert fit_lognormal([2.0, 2.0, 2.0]) is None  # sigma 0
    assert fit_lognormal([0.0, -1.0]) is None  # needs positive values


def test_ks_statistic_exact_small() -> None:
    # Uniform CDF on [0,1], one point at 0.5: D = max(1 - 0.5, 0.5 - 0) = 0.5
    assert ks_statistic([0.5], lambda x: x) == pytest.approx(0.5)
    assert lognormal_cdf(math.e, 1.0, 1.0) == pytest.approx(0.5)
    assert lognormal_cdf(0.0, 1.0, 1.0) == 0.0


def test_duration_excludes_missing() -> None:
    assert duration(tc("a", T.READ_FILE, dur=2.5)) == 2.5
    assert duration(tc("a", T.READ_FILE, dur=None)) is None


def test_tool_profiles_counts_and_rates() -> None:
    calls = [
        tc("r1", T.READ_FILE, dur=1.0, out=100),
        tc("r2", T.READ_FILE, dur=3.0, out=300, step=1),
        tc("r3", T.READ_FILE, dur=None, status=ToolStatus.ERROR, step=2),
        tc("t1", T.RUN_TESTS, dur=10.0, status=ToolStatus.ERROR, step=3),
        tc("t2", T.RUN_TESTS, dur=20.0, status=ToolStatus.DENIED, step=4),
    ]
    profs = {p.tool: p for p in tool_profiles([sess(calls)])}
    r = profs["read_file"]
    assert (r.count, r.timed) == (3, 2)
    assert r.p50_s == 2.0
    assert r.total_s == 4.0
    assert r.error_rate == pytest.approx(1 / 3)
    assert r.output_bytes_p50 == 100.0  # median of 100, 300, 10
    t = profs["run_tests"]
    assert t.denied == 1
    assert t.error_rate == pytest.approx(0.5)
    # sorted by total time, largest first
    assert next(p.tool for p in tool_profiles([sess(calls)])) == "run_tests"
    assert t.to_json()["tool"] == "run_tests"


def test_invalidation_rules() -> None:
    edit = tc("e", T.EDIT_FILE, "src/a.py")
    assert invalidates(edit, "src/a.py")
    assert invalidates(edit, "src")  # directory listing / search under src
    assert invalidates(edit, None)  # repo-wide search
    assert not invalidates(edit, "src/b.py")
    assert not invalidates(edit, "sr")  # prefix but not a parent dir
    assert invalidates(tc("x", T.RUN_SHELL_WRITE, None, command="rm -rf x"), "src/b.py")
    assert invalidates(tc("x", T.SUBAGENT, None), "src/b.py")
    assert not invalidates(tc("x", T.READ_FILE, "src/a.py"), "src/a.py")
    assert not invalidates(tc("x", T.TODO, None), "src/a.py")


def test_repeat_reads() -> None:
    calls = [
        tc("r1", T.READ_FILE, "a.py"),
        tc("r2", T.READ_FILE, "a.py", step=1),  # repeat
        tc("r3", T.READ_FILE, "b.py", step=1),
        tc("e1", T.EDIT_FILE, "a.py", step=2),
        tc("r4", T.READ_FILE, "a.py", step=3),  # not a repeat: a.py was edited
        tc("r5", T.READ_FILE, "b.py", step=3),  # repeat: edit did not touch b.py
        tc("s1", T.RUN_SHELL_WRITE, None, step=4, command="make"),
        tc("r6", T.READ_FILE, "b.py", step=5),  # not a repeat: unknown write
        tc("f1", T.READ_FILE, "c.py", step=6, status=ToolStatus.ERROR),
        tc("f2", T.READ_FILE, "c.py", step=7),  # earlier one failed: not a repeat
    ]
    assert [c.call_id for c in repeat_reads(sess(calls))] == ["r2", "r5"]


def test_tests_after_edits() -> None:
    calls = [
        tc("t0", T.RUN_TESTS, None, command="pytest"),  # no edit before
        tc("e1", T.EDIT_FILE, "a.py", step=1),
        tc("t1", T.RUN_TESTS, None, step=2, command="pytest"),  # after edit
        tc("t2", T.RUN_TESTS, None, step=3, command="pytest"),  # no edit since t1
        tc("e2", T.WRITE_FILE, "b.py", step=4, status=ToolStatus.DENIED),
        tc("t3", T.RUN_TESTS, None, step=5, command="pytest"),  # denied write ≠ edit
        tc("e3", T.EDIT_FILE, "c.py", step=6),
        tc("t4", T.RUN_TESTS, None, step=7, command="pytest"),
    ]
    assert [c.call_id for c in runs_after_edits(sess(calls))] == ["t1", "t4"]
