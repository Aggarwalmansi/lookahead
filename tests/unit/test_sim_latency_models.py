"""Simulator latency models (PRD 12.2)."""

from __future__ import annotations

import json
import math
import random

import pytest
from hypothesis import given
from hypothesis import strategies as st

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
from lookahead.sim.latency_models import (
    POOLED,
    LatencyModels,
    fit_latency_models,
    model_family,
)


def tc(
    i: int,
    tool: T,
    dur: float | None,
    *,
    raw: str | None = None,
    status: ToolStatus = ToolStatus.OK,
) -> ToolCall:
    return ToolCall(
        call_id=f"c{i}",
        step_idx=i,
        tool_raw=raw or tool.value,
        tool=tool,
        args_canonical={},
        args_key=args_key(tool.value, {}),
        effect=Effect.UNKNOWN,
        t_start=0.0 if dur is not None else None,
        t_end=dur,
        status=status,
    )


def sess(
    calls: list[ToolCall],
    llm: list[float] | None = None,
    *,
    model: str = "claude-opus-5-5",
    tq: TimingQuality = TimingQuality.EXACT,
    sid: str = "s",
) -> Session:
    llm = llm or []
    n = max(len(calls), len(llm))
    by = {c.step_idx: c for c in calls}
    steps = []
    for i in range(n):
        lc = None
        if i < len(llm):
            lc = LLMCall(step_idx=i, t_request=0.0, t_end=llm[i], model=model)
        steps.append(Step(step_idx=i, llm_call=lc, tool_calls=[by[i]] if i in by else []))
    return Session(
        session_id=sid,
        source=Source.SIMULATED,
        agent="test",
        repo_id="r",
        timing_quality=tq,
        steps=steps,
    )


def lognormal_session(tool: T, n: int, mu: float, sigma: float, seed: int) -> Session:
    rng = random.Random(seed)
    return sess([tc(i, tool, rng.lognormvariate(mu, sigma)) for i in range(n)])


def test_model_family() -> None:
    assert model_family("claude-opus-5-5") == "claude-opus"
    assert model_family("claude-sonnet-5-5-20261001") == "claude-sonnet"
    assert model_family("gpt-4o") == "gpt"
    assert model_family("openai/gpt-4o") == "gpt"
    assert model_family("o3-mini") == "o3-mini"
    assert model_family("Gemini-2.5-Pro") == "gemini"
    assert model_family(None) == "unknown"
    assert model_family("") == "unknown"


def test_tool_fit_recovers_lognormal() -> None:
    m = fit_latency_models([lognormal_session(T.READ_FILE, 2000, -3.0, 0.5, seed=0)])
    f = m.tools[T.READ_FILE.value]
    assert f.n == 2000
    assert math.isclose(f.mu, -3.0, abs_tol=0.05)
    assert math.isclose(f.sigma, 0.5, abs_tol=0.05)
    rng = random.Random(1)
    xs = sorted(m.tool_draw("read_file", rng).seconds for _ in range(2000))
    assert math.isclose(math.log(xs[1000]), -3.0, abs_tol=0.1)  # median = e^mu


def test_small_tool_falls_back_to_pooled() -> None:
    s = sess([tc(i, T.RUN_TESTS, 2.0 + i) for i in range(10)] + [tc(10, T.READ_FILE, 0.1)])
    m = fit_latency_models([s])
    assert "read_file" not in m.tools  # one sample: no fit at all
    rng = random.Random(0)
    assert m.tool_draw("run_tests", rng).source == "tool:run_tests"
    assert m.tool_draw("read_file", rng).source == f"tool:{POOLED}"
    assert m.tool_draw("never_seen", rng).source == f"tool:{POOLED}"
    assert m.tools[POOLED].n == 11


def test_min_n_applies_to_existing_fits() -> None:
    s = sess([tc(i, T.LIST_DIR, 0.01 * (i + 1)) for i in range(3)])
    m = fit_latency_models([s], min_n=4)
    assert m.tools["list_dir"].n == 3
    assert m.tool_draw("list_dir", random.Random(0)).source == f"tool:{POOLED}"


def test_unexecuted_human_and_untimed_calls_are_excluded() -> None:
    s = sess(
        [
            tc(0, T.READ_FILE, 1.0),
            tc(1, T.READ_FILE, 1.5, status=ToolStatus.ERROR),
            tc(2, T.READ_FILE, 50.0, status=ToolStatus.DENIED),
            tc(3, T.READ_FILE, 50.0, status=ToolStatus.CANCELLED),
            tc(4, T.OTHER, 300.0, raw="AskUserQuestion"),
            tc(5, T.READ_FILE, None),
            tc(6, T.READ_FILE, 0.0),
        ]
    )
    m = fit_latency_models([s])
    assert m.tools["read_file"].n == 2
    assert "other" not in m.tools


def test_exact_sessions_win_over_approximate() -> None:
    exact = sess([tc(i, T.READ_FILE, 0.1 + 0.01 * i) for i in range(6)], sid="e")
    approx = sess(
        [tc(i, T.READ_FILE, 10.0 + i) for i in range(6)], tq=TimingQuality.APPROXIMATE, sid="a"
    )
    m = fit_latency_models([approx, exact])
    assert m.timing_quality is TimingQuality.EXACT
    assert m.n_sessions == 1
    assert m.tools["read_file"].n == 6
    assert math.exp(m.tools["read_file"].mu) < 1.0

    m2 = fit_latency_models([approx])
    assert m2.timing_quality is TimingQuality.APPROXIMATE
    assert math.exp(m2.tools["read_file"].mu) > 10.0


def test_no_timing_raises_on_draw() -> None:
    s = sess([tc(0, T.READ_FILE, None)], tq=TimingQuality.NONE)
    m = fit_latency_models([s])
    assert m.timing_quality is TimingQuality.NONE
    assert m.n_sessions == 0
    with pytest.raises(LookupError, match="tool"):
        m.tool_draw("read_file", random.Random(0))
    with pytest.raises(LookupError, match="LLM"):
        m.llm_draw("claude-opus-5-5", random.Random(0))


def test_llm_empirical_by_family_with_pooled_fallback() -> None:
    opus = sess([], [1.0, 2.0, 3.0, 4.0, 5.0], model="claude-opus-5-5", sid="o")
    haiku = sess([], [0.5, 0.6], model="claude-haiku-5-5", sid="h")
    m = fit_latency_models([opus, haiku])
    assert m.llm["claude-opus"] == (1.0, 2.0, 3.0, 4.0, 5.0)
    assert m.llm[POOLED] == (0.5, 0.6, 1.0, 2.0, 3.0, 4.0, 5.0)
    rng = random.Random(0)
    d = m.llm_draw("claude-opus-4-1", rng)  # same family, other version
    assert d.source == "llm:claude-opus"
    assert d.seconds in m.llm["claude-opus"]
    assert m.llm_draw("claude-haiku-5-5", rng).source == f"llm:{POOLED}"  # 2 < min_n
    assert m.llm_draw(None, rng).source == f"llm:{POOLED}"


def test_llm_model_falls_back_to_session_model() -> None:
    s = sess([], [1.0] * 5)
    s.steps[0].llm_call.model = None  # type: ignore[union-attr]
    s.model = "gpt-4o"
    m = fit_latency_models([s])
    assert len(m.llm["gpt"]) == 1
    assert len(m.llm["claude-opus"]) == 4


def test_draws_are_seeded_and_carry_version() -> None:
    m = fit_latency_models([lognormal_session(T.RUN_TESTS, 50, 1.0, 0.8, seed=3)])
    a = [m.tool_draw("run_tests", random.Random(7)) for _ in range(3)]
    b = [m.tool_draw("run_tests", random.Random(7)) for _ in range(3)]
    assert a == b
    assert all(d.version == m.version for d in a)
    assert m.version.startswith("lm1-")


def test_version_depends_on_contents() -> None:
    a = fit_latency_models([lognormal_session(T.RUN_TESTS, 50, 1.0, 0.8, seed=3)])
    b = fit_latency_models([lognormal_session(T.RUN_TESTS, 50, 1.0, 0.8, seed=3)])
    c = fit_latency_models([lognormal_session(T.RUN_TESTS, 50, 1.0, 0.8, seed=4)])
    assert a.version == b.version
    assert a.version != c.version
    assert fit_latency_models([lognormal_session(T.RUN_TESTS, 50, 1.0, 0.8, seed=3)],
                              min_n=6).version != a.version  # fmt: skip


def test_json_round_trip() -> None:
    s = lognormal_session(T.RUN_TESTS, 40, 1.0, 0.8, seed=5)
    s.steps[0].llm_call = LLMCall(step_idx=0, t_request=0.0, t_end=3.25, model="gpt-4o")
    m = fit_latency_models([s])
    d = json.loads(json.dumps(m.to_json()))
    back = LatencyModels.from_json(d)
    assert back.version == m.version
    assert back.to_json() == m.to_json()
    assert back.tool_draw("run_tests", random.Random(2)) == m.tool_draw(
        "run_tests", random.Random(2)
    )


def test_from_json_rejects_bad_files() -> None:
    d = fit_latency_models([lognormal_session(T.RUN_TESTS, 20, 1.0, 0.8, seed=5)]).to_json()
    with pytest.raises(ValueError, match="format"):
        LatencyModels.from_json({**d, "format": "other"})
    tampered = json.loads(json.dumps(d))
    tampered["tools"]["run_tests"]["mu"] += 1.0
    with pytest.raises(ValueError, match="does not match"):
        LatencyModels.from_json(tampered)


@given(
    seed=st.integers(0, 2**32 - 1),
    mu=st.floats(-6.0, 4.0),
    sigma=st.floats(0.05, 2.5),
)
def test_draws_positive_and_finite(seed: int, mu: float, sigma: float) -> None:
    m = fit_latency_models([lognormal_session(T.RUN_SHELL_READ, 30, mu, sigma, seed=seed)])
    rng = random.Random(seed)
    for tool in ("run_shell_read", "missing"):
        x = m.tool_draw(tool, rng).seconds
        assert x > 0
        assert math.isfinite(x)
