"""Day 2 acceptance: Claude Code log ingester on redacted real fixtures.

PRD 5.1/5.5: ingest of every fixture is lossless for tool order, names,
args keys and usage; 100% of fixture tool_use ids are matched to results.
The checks below re-derive each quantity from the raw JSONL independently
of the ingester and compare.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from lookahead.ingest.claude_code_logs import discover, ingest_dir, parse_file
from lookahead.ltf.io import write_sessions
from lookahead.ltf.schema import (
    CanonicalTool,
    Effect,
    EventKind,
    Source,
    TimingQuality,
    ToolStatus,
)
from lookahead.ltf.validate import validate_file

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "claude_code"
REAL_ROOT = FIX / "projects"
REAL = sorted(REAL_ROOT.glob("*/*.jsonl"))
SYN_ROOT = FIX / "synthetic"
SYN = SYN_ROOT / "-work-repo" / "11111111-2222-4333-8444-555555555555.jsonl"


def raw_records(path: Path) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def raw_tool_uses(path: Path) -> list[tuple[str, str, Any]]:
    seen: set[str] = set()
    out = []
    for r in raw_records(path):
        if r.get("type") != "assistant":
            continue
        for b in r["message"].get("content", []):
            if b.get("type") == "tool_use" and b["id"] not in seen:
                seen.add(b["id"])
                out.append((b["id"], b["name"], b.get("input")))
    return out


def raw_result_ids(path: Path) -> set[str]:
    ids = set()
    for r in raw_records(path):
        c = r.get("message", {}).get("content") if r.get("type") == "user" else None
        if isinstance(c, list):
            ids |= {b["tool_use_id"] for b in c if b.get("type") == "tool_result"}
    return ids


def raw_usage(path: Path) -> dict[str, int]:
    per_msg: dict[str, dict[str, int]] = {}
    for r in raw_records(path):
        if r.get("type") == "assistant":
            per_msg[r["message"]["id"]] = r["message"].get("usage", {})
    tot: dict[str, int] = defaultdict(int)
    for u in per_msg.values():
        for k in (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "output_tokens",
        ):
            tot[k] += u.get(k) or 0
    tot["messages"] = len(per_msg)
    return dict(tot)


def test_real_fixtures_present() -> None:
    assert len(REAL) == 3


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.parent.name)
def test_lossless_tool_order_names(path: Path) -> None:
    res = parse_file(path, REAL_ROOT)
    calls = res.session.tool_calls()
    assert [(c.call_id, c.tool_raw) for c in calls] == [(i, n) for i, n, _ in raw_tool_uses(path)]


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.parent.name)
def test_all_tool_use_ids_matched(path: Path) -> None:
    res = parse_file(path, REAL_ROOT)
    raw_ids = {i for i, _, _ in raw_tool_uses(path)}
    assert raw_ids <= raw_result_ids(path)
    assert res.stats.tool_uses == len(raw_ids)
    assert res.stats.matched == len(raw_ids)
    assert res.stats.unmatched_tool_use_ids == []
    assert all("result_missing" not in c.output_features for c in res.session.tool_calls())


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.parent.name)
def test_args_key_equality_classes_preserved(path: Path) -> None:
    """Two calls share an args_key iff their raw inputs are equal (ignoring
    the label-only ``description`` field of Bash/Task/Agent)."""
    res = parse_file(path, REAL_ROOT)
    calls = res.session.tool_calls()
    raw = raw_tool_uses(path)

    def norm(name: str, inp: Any) -> str:
        if isinstance(inp, dict) and name in {"Bash", "Task", "Agent"}:
            inp = {k: v for k, v in inp.items() if k != "description"}
        return name + json.dumps(inp, sort_keys=True)

    for (_, n1, i1), c1 in zip(raw, calls, strict=True):
        for (_, n2, i2), c2 in zip(raw, calls, strict=True):
            if norm(n1, i1) == norm(n2, i2):
                assert c1.args_key == c2.args_key


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.parent.name)
def test_usage_lossless(path: Path) -> None:
    res = parse_file(path, REAL_ROOT)
    llm = [s.llm_call for s in res.session.steps if s.llm_call is not None]
    want = raw_usage(path)
    assert len(llm) == want["messages"] == len(res.session.steps)
    assert sum(c.input_tokens or 0 for c in llm) == want["input_tokens"]
    assert sum(c.cache_read_tokens or 0 for c in llm) == want["cache_read_input_tokens"]
    assert sum(c.cache_write_tokens or 0 for c in llm) == want["cache_creation_input_tokens"]
    assert sum(c.output_tokens or 0 for c in llm) == want["output_tokens"]


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.parent.name)
def test_real_fixture_timing_and_validity(path: Path, tmp_path: Path) -> None:
    res = parse_file(path, REAL_ROOT)
    s = res.session
    assert s.source == Source.CLAUDE_CODE_LOG
    assert s.timing_quality == TimingQuality.APPROXIMATE
    assert s.started_at is not None
    for c in s.tool_calls():
        assert c.t_issue is not None
        assert c.t_end is not None
        assert c.t_end >= c.t_issue
    for st in s.steps:
        assert st.llm_call is not None
        assert st.llm_call.t_end is not None
    out = tmp_path / "out.ltf.jsonl"
    write_sessions(out, [s])
    rep = validate_file(out)
    assert rep.ok, rep.errors[:5]


def test_no_content_in_ltf(tmp_path: Path) -> None:
    """Privacy: outputs and prompts never reach LTF (ADR 0002)."""
    res = parse_file(SYN, SYN_ROOT)
    out = tmp_path / "s.jsonl"
    write_sessions(out, [res.session])
    text = out.read_text()
    for secret in ("Traceback", "fix the bug", "nobody asked", "subagent report", "foo\\n"):
        assert secret not in text


# ---------------------------------------------------------------- synthetic


@pytest.fixture(scope="module")
def syn() -> Any:
    return parse_file(SYN, SYN_ROOT)


def test_synthetic_stats(syn: Any) -> None:
    st = syn.stats
    assert st.bad_lines == 1
    assert st.unknown_types == {"some-future-thing": 1}
    assert st.ignored_types.get("queue-operation") == 1
    assert st.tool_uses == 7
    assert st.matched == 6
    assert st.unmatched_tool_use_ids == ["tu_7"]
    assert st.orphan_result_ids == ["tu_orphan"]
    assert st.versions == {"2.1.330": syn.stats.versions["2.1.330"]}
    meta = syn.session.meta
    assert meta["source_session_id"] == "11111111-2222-4333-8444-555555555555"
    assert meta["format"]["api_request_records"] is True
    assert meta["format"]["split_messages"] is True


def test_synthetic_steps_and_parallel_batch(syn: Any) -> None:
    s = syn.session
    assert len(s.steps) == 7
    first = s.steps[0]
    assert [c.call_id for c in first.tool_calls] == ["tu_1", "tu_2"]
    assert {c.batch_idx for c in first.tool_calls} == {0}
    llm = first.llm_call
    assert llm.t_request == pytest.approx(0.1)  # from api-request record
    assert llm.t_end == pytest.approx(2.6)  # last block of msg_1
    assert (llm.input_tokens, llm.cache_read_tokens, llm.cache_write_tokens) == (10, 1000, 200)
    assert llm.output_tokens == 50
    assert llm.stop_reason == "tool_use"
    assert llm.model == "claude-opus-5-5"
    # No api-request: request time falls back to the previous tool result.
    assert s.steps[1].llm_call.t_request == pytest.approx(3.1)
    assert s.steps[6].llm_call.stop_reason == "end_turn"
    assert s.model == "claude-opus-5-5"
    assert s.agent == "claude-code"
    assert s.agent_version == "2.1.330"


def test_synthetic_tool_calls(syn: Any) -> None:
    calls = {c.call_id: c for c in syn.session.tool_calls()}
    read = calls["tu_1"]
    assert read.tool == CanonicalTool.READ_FILE
    assert read.effect == Effect.LOCAL_READ
    assert read.args_canonical == {"file_path": "src/a.py"}  # relative to cwd
    assert (read.t_issue, read.t_start, read.t_end) == pytest.approx((2.5, 2.5, 3.0))
    assert read.status == ToolStatus.OK
    assert read.output_features["has_traceback"] is True
    assert read.output_features["n_paths_mentioned"] == 1
    assert read.output_bytes == len(
        b'Traceback (most recent call last):\n  File "src/a.py", line 3\n'
    )
    assert read.output_sha256 is not None
    assert read.output_tokens_est is not None

    grep = calls["tu_2"]
    assert grep.tool == CanonicalTool.SEARCH_TEXT
    assert grep.output_features["n_paths_mentioned"] == 2
    assert len(grep.output_features["paths_mentioned_hashes"]) == 2

    test = calls["tu_3"]
    assert test.tool == CanonicalTool.RUN_TESTS
    assert test.effect == Effect.UNKNOWN
    assert test.args_canonical == {"command": "pytest tests/"}  # description dropped
    assert test.status == ToolStatus.ERROR
    assert test.output_features["test_failed"] is True

    assert calls["tu_4"].status == ToolStatus.DENIED
    assert calls["tu_5"].status == ToolStatus.CANCELLED
    assert calls["tu_5"].output_features["permission_prompted"] is True
    assert calls["tu_6"].tool == CanonicalTool.SUBAGENT
    assert calls["tu_6"].output_features["subagent_id"] == "abc123"
    mcp = calls["tu_7"]
    assert (mcp.server, mcp.tool) == ("github", CanonicalTool.MCP_READ)
    assert mcp.status == ToolStatus.CANCELLED
    assert mcp.output_features["result_missing"] is True
    assert mcp.t_end is None


def test_synthetic_events(syn: Any) -> None:
    ev = syn.session.events
    prompts = [e for e in ev if e.kind == EventKind.USER_PROMPT]
    assert [(e.t, e.data["source"]) for e in prompts] == [(0.0, "sdk"), (30.0, "system")]
    assert [e.t for e in ev if e.kind == EventKind.COMPACTION] == [21.0]
    perms = [e for e in ev if e.kind == EventKind.PERMISSION_DECISION]
    assert [(e.call_id, e.data["decision"]) for e in perms] == [
        ("tu_4", "reject"),
        ("tu_5", "accept"),
    ]


def test_subagent_linked_not_double_counted(tmp_path: Path) -> None:
    results = ingest_dir(SYN_ROOT)
    assert len(results) == 2
    parent, child = results
    assert child.session.parent_session_id == parent.session.session_id
    assert child.session.meta["is_subagent"] is True
    assert child.session.meta["agent_id"] == "abc123"
    assert child.session.meta["parent_call_id"] == "tu_6"
    assert [c.call_id for c in child.session.tool_calls()] == ["tus_1"]
    # Subagent calls are not in the parent.
    assert "tus_1" not in {c.call_id for c in parent.session.tool_calls()}
    assert child.session.model == "claude-haiku-5-5"


def test_session_ids_stable_and_discover(tmp_path: Path) -> None:
    a = parse_file(SYN, SYN_ROOT).session.session_id
    b = parse_file(SYN, SYN_ROOT).session.session_id
    assert a == b
    found = discover(SYN_ROOT)
    assert [p.name for p in found] == [SYN.name, "agent-abc123.jsonl"]
    assert discover(tmp_path / "missing") == []


def test_empty_and_garbage_files(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    p = root / "-x" / "empty.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text("")
    res = parse_file(p, root)
    assert res.session.steps == []
    assert res.session.timing_quality == TimingQuality.NONE
    p.write_text("garbage\n[1,2]\n")
    res = parse_file(p, root)
    assert res.stats.bad_lines == 2
