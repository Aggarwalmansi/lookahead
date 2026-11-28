"""Critical path (PRD 6.2) and Amdahl ceiling."""

from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.ltf.io import read_sessions
from lookahead.ltf.schema import Session
from lookahead.profile.amdahl import Ceiling, amdahl, ceiling, combine, hideable_s
from lookahead.profile.critical_path import CycleError, critical_path, longest_path, step_dag
from lookahead.profile.decompose import decompose

EXACT = Path(__file__).resolve().parents[1] / "fixtures" / "ltf" / "exact.ltf.jsonl"


def ss() -> dict[str, Session]:
    return {s.session_id: s for s in read_sessions(EXACT)}


def test_longest_path_small() -> None:
    #   0(1) -> 1(5) -> 3(1)
    #   0(1) -> 2(2) -> 3(1)
    length, path = longest_path([1, 5, 2, 1], [(0, 1), (0, 2), (1, 3), (2, 3)])
    assert length == 7
    assert path == [0, 1, 3]
    assert longest_path([], []) == (0.0, [])


def test_longest_path_rejects_cycles() -> None:
    with pytest.raises(CycleError):
        longest_path([1, 1], [(0, 1), (1, 0)])


@st.composite
def dags(draw: st.DrawFn) -> tuple[list[float], list[tuple[int, int]]]:
    n = draw(st.integers(1, 7))
    w = draw(st.lists(st.floats(0, 100), min_size=n, max_size=n))
    pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
    edges = draw(st.lists(st.sampled_from(pairs), unique=True)) if pairs else []
    return w, edges


def _brute(w: list[float], edges: list[tuple[int, int]]) -> float:
    succ = {i: [j for a, j in edges if a == i] for i in range(len(w))}
    best = 0.0
    for start in range(len(w)):
        stack = [(start, w[start])]
        while stack:
            node, acc = stack.pop()
            best = max(best, acc)
            stack.extend((j, acc + w[j]) for j in succ[node])
    return best


@given(dags())
def test_longest_path_matches_brute_force(dag: tuple[list[float], list[tuple[int, int]]]) -> None:
    w, edges = dag
    length, path = longest_path(w, edges)
    assert length == pytest.approx(_brute(w, edges))
    assert sum(w[i] for i in path) == pytest.approx(length)
    assert all(pair in edges for pair in itertools.pairwise(path))


def test_step_dag_shape() -> None:
    dag = step_dag(ss()["par"])
    # llm0, p1, p2 (batch 0), p3 (batch 1), llm1
    assert dag.labels == ["llm:0", "tool:p1", "tool:p2", "tool:p3", "llm:1"]
    assert sorted(dag.edges) == [(0, 1), (0, 2), (1, 3), (2, 3), (3, 4)]


@pytest.mark.parametrize(
    ("sid", "length", "llm", "tool"),
    [("seq", 13.3, 6.8, 6.5), ("par", 8.0, 4.0, 4.0), ("overlap", 8.0, 5.0, 3.0)],
)
def test_critical_path_by_hand(sid: str, length: float, llm: float, tool: float) -> None:
    cp = critical_path(ss()[sid])
    assert cp.length_s == pytest.approx(length)
    assert cp.llm_s == pytest.approx(llm)
    assert cp.tool_s == pytest.approx(tool)


def test_amdahl_formula() -> None:
    assert amdahl(0.0) == 1.0
    assert amdahl(0.5) == pytest.approx(2.0)
    assert amdahl(0.5, 2.0) == pytest.approx(1 / (0.5 + 0.25))
    assert amdahl(1.0) == math.inf
    with pytest.raises(ValueError, match="f must be"):
        amdahl(1.5)
    with pytest.raises(ValueError, match="s must be"):
        amdahl(0.5, 0.0)


@pytest.mark.parametrize(
    ("sid", "hide", "f"),
    [
        ("seq", 2.0 + 2.8, 4.8 / (20 - 6)),  # active = wall 20 - human 6
        ("par", 2.0, 2.0 / (12 - 3.5)),  # step tool path 3 + 1 capped by its LLM time 2
        ("overlap", 2.0, 0.2),  # 3 s hideable, capped by the 2 s actually stalled
    ],
)
def test_ceiling_by_hand(sid: str, hide: float, f: float) -> None:
    s = ss()[sid]
    d = decompose(s)
    assert d is not None
    c = ceiling(s, d)
    assert c.hideable_s == pytest.approx(hide)
    assert c.f == pytest.approx(f)
    assert c.s_max == pytest.approx(1 / (1 - f))


def test_hideable_raw_is_uncapped() -> None:
    assert hideable_s(ss()["overlap"]) == pytest.approx(3.0)


def test_combine_is_time_weighted() -> None:
    a = Ceiling(active_s=10, hideable_s=5, f=0.5, s_max=2.0)
    b = Ceiling(active_s=30, hideable_s=0, f=0.0, s_max=1.0)
    c = combine([a, b])
    assert c.f == pytest.approx(5 / 40)
    assert c.s_max == pytest.approx(1 / (1 - 5 / 40))
    assert combine([]) == Ceiling(0.0, 0.0, 0.0, 1.0)


def test_interactive_tools_are_human_time_not_hideable() -> None:
    """AskUserQuestion's duration is the user answering (found on real logs)."""
    s = ss()["seq"]
    q = s.steps[0].tool_calls[0].model_copy(update={"tool_raw": "AskUserQuestion"})
    s = s.model_copy(
        update={"steps": [s.steps[0].model_copy(update={"tool_calls": [q]}), *s.steps[1:]]}
    )
    d = decompose(s)
    assert d is not None
    assert d.tool_stall_s == pytest.approx(4.5)  # only run_tests left
    assert d.human_prompt_s == pytest.approx(6.0 + 2.0)
    assert hideable_s(s) == pytest.approx(2.8)
