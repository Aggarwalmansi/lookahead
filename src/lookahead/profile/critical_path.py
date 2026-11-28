"""Critical path through a session's step DAG (PRD 6.2).

Nodes are LLM calls and tool calls, weighted by their duration (unknown = 0;
tool duration is execution only, ``t_end - t_start``, so permission waits are
not on the path). Edges: LLM call of step *i* -> every call of its first
batch; every call of batch *b* -> every call of batch *b+1*; the last batch
(or the LLM call, if the step has no tools) -> the next step's LLM call.

The critical path is the longest weighted path, found in topological order
(Kahn) in O(V + E).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lookahead.ltf.schema import LLMCall, Session, ToolCall


class CycleError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Dag:
    weights: list[float]
    edges: list[tuple[int, int]]
    labels: list[str]


@dataclass(frozen=True, slots=True)
class CriticalPath:
    length_s: float
    llm_s: float
    tool_s: float
    nodes: list[str]


def longest_path(
    weights: Sequence[float], edges: Sequence[tuple[int, int]]
) -> tuple[float, list[int]]:
    """Longest node-weighted path in a DAG: ``(length, node indices)``."""
    n = len(weights)
    if n == 0:
        return 0.0, []
    succ: list[list[int]] = [[] for _ in range(n)]
    indeg = [0] * n
    for a, b in edges:
        succ[a].append(b)
        indeg[b] += 1
    best = [float(w) for w in weights]
    prev = [-1] * n
    queue = [i for i in range(n) if indeg[i] == 0]
    seen = 0
    while queue:
        u = queue.pop()
        seen += 1
        for v in succ[u]:
            if best[u] + weights[v] > best[v]:
                best[v] = best[u] + weights[v]
                prev[v] = u
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(v)
    if seen != n:
        raise CycleError("graph has a cycle")
    end = max(range(n), key=lambda i: best[i])
    path = [end]
    while prev[path[-1]] >= 0:
        path.append(prev[path[-1]])
    return best[end], path[::-1]


def llm_duration(lc: LLMCall | None) -> float:
    if lc is None or lc.t_request is None or lc.t_end is None:
        return 0.0
    return lc.t_end - lc.t_request


def tool_duration(c: ToolCall) -> float:
    if c.t_start is None or c.t_end is None:
        return 0.0
    return c.t_end - c.t_start


def batches(calls: Sequence[ToolCall]) -> list[list[ToolCall]]:
    by: dict[int, list[ToolCall]] = {}
    for c in calls:
        by.setdefault(c.batch_idx, []).append(c)
    return [by[k] for k in sorted(by)]


def step_dag(session: Session) -> Dag:
    weights: list[float] = []
    labels: list[str] = []
    edges: list[tuple[int, int]] = []
    frontier: list[int] = []

    def add(w: float, label: str) -> int:
        weights.append(w)
        labels.append(label)
        return len(weights) - 1

    for step in session.steps:
        node = add(llm_duration(step.llm_call), f"llm:{step.step_idx}")
        edges.extend((f, node) for f in frontier)
        frontier = [node]
        for batch in batches(step.tool_calls):
            ids = [add(tool_duration(c), f"tool:{c.call_id}") for c in batch]
            edges.extend((f, i) for f in frontier for i in ids)
            frontier = ids
    return Dag(weights, edges, labels)


def critical_path(session: Session) -> CriticalPath:
    dag = step_dag(session)
    length, path = longest_path(dag.weights, dag.edges)
    llm = sum(dag.weights[i] for i in path if dag.labels[i].startswith("llm:"))
    return CriticalPath(
        length_s=length,
        llm_s=llm,
        tool_s=length - llm,
        nodes=[dag.labels[i] for i in path],
    )
