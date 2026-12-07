"""Simulator replay, trace loading and sweeps (PRD 12.1, 12.3, 12.4; day 11)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lookahead.ltf.schema import TimingQuality
from lookahead.profile.tools import LogNormalFit
from lookahead.sim.latency_models import POOLED, LatencyModels
from lookahead.sim.replay import SimConfig, simulate
from lookahead.sim.sweep import bootstrap, run, s1_configs, summarise
from lookahead.sim.trace import engine_call, kind_of, session_from_records, stream_sessions

LM = LatencyModels(
    tools={POOLED: LogNormalFit(mu=0.0, sigma=0.5, ks_d=0.0, n=50)},
    llm={POOLED: tuple(float(x) for x in range(2, 12))},
    timing_quality=TimingQuality.APPROXIMATE,
    n_sessions=1,
)


def call(
    tool: str, raw: str, args: dict[str, Any], t0: float, t1: float, batch: int = 0
) -> dict[str, Any]:
    return {
        "call_id": f"c{t0}",
        "tool": tool,
        "tool_raw": raw,
        "args_canonical": args,
        "batch_idx": batch,
        "status": "ok",
        "t_start": t0,
        "t_end": t1,
    }


def session(steps: list[list[dict[str, Any]]], llm_s: float = 3.0, sid: str = "s1") -> Any:
    header = {
        "session_id": sid,
        "source": "simulated",
        "agent": "claude-code",
        "repo_id": "r",
        "model": "claude-opus-5-5",
        "timing_quality": "exact",
    }
    recs = []
    for i, calls in enumerate(steps):
        for c in calls:
            c["step_idx"] = i
        recs.append(
            {
                "step_idx": i,
                "llm_call": {"step_idx": i, "t_request": 0.0, "t_end": llm_s},
                "tool_calls": calls,
            }
        )
    return session_from_records(header, recs)


def edit_loop(n: int = 6) -> Any:
    """read a.py, run tests, edit a.py, run tests, ... : the loop speculation is for."""
    steps: list[list[dict[str, Any]]] = []
    for i in range(n):
        steps.append([call("read_file", "Read", {"file_path": "a.py"}, 0, 0.5)])
        steps.append([call("run_tests", "Bash", {"command": "pytest -q"}, 0, 2.0)])
        steps.append(
            [call("edit_file", "Edit", {"file_path": "a.py", "new_string": f"v{i}"}, 0, 0.2)]
        )
    steps.append([])  # a final step with no tool call
    return session(steps)


def test_kinds_follow_the_effect_model() -> None:
    assert kind_of("read_file", "h", None) == "file"
    assert kind_of("read_file", None, None) == "tree"
    assert kind_of("search_text", None, None) == "tree"
    assert kind_of("run_shell_read", None, "git status") == "tree"
    assert kind_of("run_tests", None, "pytest -q") == "test"
    assert kind_of("run_tests", None, None) == "test"
    assert kind_of("run_shell_write", None, "rm -rf x") == "unknown"
    assert kind_of("run_build", None, None) == "unknown"
    assert kind_of("edit_file", "h", None) == "write"
    assert kind_of("edit_file", None, None) == "unknown"
    assert kind_of("web_fetch", None, None) == "net"
    assert kind_of("todo", None, None) == "inert"
    assert kind_of("subagent", None, None) == "unknown"
    a, b = engine_call("file", "s", "h"), engine_call("file", "s", "h")
    assert a.key == b.key
    assert engine_call("file", "s", "h").key != engine_call("file", "s2", "h").key


def test_trace_loading_from_records_and_file(tmp_path: Path) -> None:
    s = edit_loop(2)
    assert s.n_calls == 6
    assert [c.kind for st in s.steps for c in st.calls] == ["file", "test", "write"] * 2
    assert s.steps[0].llm_s == 3.0
    assert s.steps[0].calls[0].recorded_s == 0.5
    assert s.seq.events[-1].is_end
    # Streaming from an LTF file, with a filter on session ids.
    lines = []
    for sid in ("x1", "x2"):
        lines.append(
            {
                "record": "session",
                "session_id": sid,
                "source": "simulated",
                "agent": "a",
                "repo_id": "r",
                "timing_quality": "none",
            }
        )
        lines.append(
            {
                "record": "step",
                "session_id": sid,
                "step_idx": 0,
                "llm_call": None,
                "tool_calls": [dict(call("read_file", "open", {"path": "f"}, 0, 1), step_idx=0)],
            }
        )
    p = tmp_path / "t.ltf.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    assert [x.session_id for x in stream_sessions(p)] == ["x1", "x2"]
    (only,) = stream_sessions(p, keep=lambda sid: sid == "x2")
    assert only.session_id == "x2"
    assert only.steps[0].llm_s is None


def test_no_speculation_reproduces_the_baseline() -> None:
    r = simulate(edit_loop(), SimConfig("none", predictor="none"), LM)
    assert r.sim_s == pytest.approx(r.baseline_s)
    assert r.speedup == pytest.approx(1.0)
    assert (r.issued, r.hits, r.stale_hits) == (0, 0, 0)
    # baseline = sum of LLM times + each step's longest call
    assert r.baseline_s == pytest.approx(19 * 3.0 + 6 * (0.5 + 2.0 + 0.2))
    assert r.ceiling > 1.0


def test_oracle_hides_tool_time_without_stale_hits() -> None:
    r = simulate(edit_loop(), SimConfig("oracle", predictor="oracle", gate="top1"), LM)
    assert r.hits + r.partial_hits > 0
    assert r.stale_hits == 0
    assert r.sim_s < r.baseline_s
    assert r.speedup <= r.ceiling + 1e-9


def test_coherence_ablation_serves_stale_results() -> None:
    """Without the snoop, a read speculated before an edit is served after it (PRD 12.3)."""
    steps: list[list[dict[str, Any]]] = []
    for i in range(6):
        steps.append([call("read_file", "Read", {"file_path": "a.py"}, 0, 0.5)])
        steps.append(
            [call("edit_file", "Edit", {"file_path": "a.py", "new_string": f"v{i}"}, 0, 0.2)]
        )
        steps.append([call("read_file", "Read", {"file_path": "a.py"}, 0, 0.5)])
    sess = session(steps)
    full = simulate(sess, SimConfig("o", predictor="oracle", gate="top1"), LM)
    none = simulate(sess, SimConfig("o", predictor="oracle", gate="top1", coherence="none"), LM)
    assert full.stale_hits == 0
    assert none.stale_hits > 0


def test_determinism_scale_and_drawn_durations() -> None:
    steps = [[call("read_file", "open", {"path": "f"}, 0, 0)] for _ in range(5)]
    for st in steps:
        for c in st:
            c.pop("t_start")
            c.pop("t_end")
    header_less = session(steps, sid="d")
    for st in header_less.steps:
        st.llm_s = None
    a = simulate(header_less, SimConfig("n", predictor="none", seed=3), LM)
    b = simulate(header_less, SimConfig("n", predictor="none", seed=3), LM)
    c = simulate(header_less, SimConfig("n", predictor="none", seed=4), LM)
    assert a.baseline_s == b.baseline_s != c.baseline_s
    x4 = simulate(header_less, SimConfig("n", predictor="none", seed=3, latency_scale=4.0), LM)
    assert x4.baseline_s > a.baseline_s  # same LLM draws, tool draws x4


def test_gates_and_budget_configs_run() -> None:
    sess = edit_loop(3)
    for gate in ("top1", "thr:0.5", "ev"):
        r = simulate(sess, SimConfig(gate, predictor="oracle", gate=gate), LM)
        assert r.stale_hits == 0
    with pytest.raises(ValueError, match="unknown gate"):
        simulate(sess, SimConfig("x", predictor="oracle", gate="bogus"), LM)


def test_sweep_run_and_summary() -> None:
    sessions = [edit_loop(2), edit_loop(3)]
    sessions[1].session_id = "s2"
    cfgs = [
        SimConfig("none", predictor="none"),
        SimConfig("oracle", predictor="oracle", gate="top1"),
    ]
    seen: list[int] = []
    rows = run(sessions, cfgs, LM, None, workers=1, progress=lambda i, n: seen.append(i))
    assert len(rows) == 4
    assert seen[-1] == 4
    summ = summarise(rows, resamples=50)
    assert set(summ) == {"none", "oracle"}
    assert summ["none"]["speedup_aggregate"] == pytest.approx(1.0)
    assert summ["oracle"]["speedup_aggregate"] > 1.0
    assert summ["oracle"]["stale_hits"] == 0
    assert 0 < summ["oracle"]["fraction_of_ceiling"] <= 1.0
    assert summ["none"]["wasted_per_saved_s"] is None
    names = [c.name for c in s1_configs((1.0, 4.0))]
    assert names == ["ev@x1", "oracle@x1", "ev@x4", "oracle@x4"]
    lo, hi = bootstrap([1.0, 2.0, 3.0], lambda x: sum(x) / len(x), 200, 0)
    assert 1.0 <= lo <= hi <= 3.0
