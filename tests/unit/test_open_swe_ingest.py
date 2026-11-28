from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lookahead.ingest.dataset_common import DatasetIngestStats, github_repo_id
from lookahead.ingest.open_swe_traces import (
    SCAFFOLDS,
    detect_repo_root,
    ingest,
    model_dir_of,
    parse_arguments,
    parse_row,
    scaffold_of,
    tool_output,
)
from lookahead.ltf.schema import CanonicalTool as T
from lookahead.ltf.schema import Effect, Outcome, Session, Source, ToolStatus
from lookahead.ltf.validate import check_session, validate_file
from tests.dataset_rows import (
    SCAFFOLD_MESSAGES,
    assistant,
    call,
    open_swe_row,
    tool,
    write_parquet,
)


def _parse(row: dict[str, Any]) -> tuple[Session, DatasetIngestStats]:
    st = DatasetIngestStats()
    return parse_row(row, st), st


def test_scaffold_and_model_dir() -> None:
    f = "data/claudecode/qwen38_27b/swe-rebench-v2/train-00000-of-00008.parquet"
    assert scaffold_of(f) == "claudecode"
    assert model_dir_of(f) == "qwen38_27b"
    assert scaffold_of("README.md") == "unknown"
    assert model_dir_of("x") is None


@pytest.mark.parametrize("scaffold", SCAFFOLDS)
def test_every_scaffold_parses_cleanly(scaffold: str) -> None:
    s, _st = _parse(open_swe_row(scaffold))
    assert s.source == Source.OPEN_SWE_TRACES
    assert s.licence == "CC-BY-4.0"
    assert s.model == "Qwen3.8-Flash-Next"
    assert s.meta["scaffold"] == scaffold
    assert s.repo_id == github_repo_id("owner/repo")
    assert check_session(s) == []
    assert "SECRET" not in s.model_dump_json()
    n_calls = sum(len(m.get("tool_calls") or []) for m in SCAFFOLD_MESSAGES[scaffold])
    assert len(s.tool_calls()) == n_calls


def test_sweagent_mapping_and_prefix_strip() -> None:
    s, _ = _parse(open_swe_row("sweagent"))
    c = s.tool_calls()
    assert [x.tool for x in c] == [T.RUN_SHELL_READ, T.READ_FILE, T.EDIT_FILE, T.SUBMIT]
    assert c[1].effect == Effect.LOCAL_READ
    assert c[2].effect == Effect.LOCAL_WRITE
    assert c[0].output_bytes == len(b"setup.py\nSECRET_OUTPUT")
    assert c[1].args_canonical == {"command": "view", "path": "a.py"}  # /testbed root
    assert all(x.call_id == f"c{i + 1}" for i, x in enumerate(c))


def test_openhands_exit_codes_and_root() -> None:
    s, _ = _parse(open_swe_row("openhands"))
    c = s.tool_calls()
    assert c[0].status == ToolStatus.ERROR
    assert c[0].output_features["status_source"] == "exit_code"
    assert c[0].tool == T.RUN_TESTS
    assert c[1].status == ToolStatus.OK
    assert c[2].status == ToolStatus.OK
    assert c[2].output_features["status_source"] == "none"
    assert [x.tool for x in c][2:] == [T.OTHER, T.SUBMIT]


def test_claudecode_parallel_positional_and_error() -> None:
    s, st = _parse(open_swe_row("claudecode"))
    assert len(s.steps) == 4
    assert [len(x.tool_calls) for x in s.steps] == [2, 1, 1, 0]
    first = s.steps[0].tool_calls
    assert [x.tool for x in first] == [T.GIT_READ, T.READ_FILE]
    assert first[0].output_bytes == len(b"abc123 commit")  # positional match
    assert "description" not in first[0].args_canonical  # type: ignore[operator]
    assert s.steps[1].tool_calls[0].status == ToolStatus.ERROR
    assert s.steps[3].llm_call is not None
    assert s.steps[3].llm_call.stop_reason == "end_turn"
    assert st.unmatched_results == st.missing_results == 0


def test_opencode_unknown_tool_counted() -> None:
    s, st = _parse(open_swe_row("opencode"))
    assert st.unknown_tools == {"opencode:frobnicate": 1}
    c = s.tool_calls()
    assert c[1].args_canonical == {"filePath": "a.py"}
    assert (c[3].tool, c[3].effect) == (T.OTHER, Effect.UNKNOWN)


def test_minisweagent_returncode_and_missing() -> None:
    s, st = _parse(open_swe_row("minisweagent"))
    c = s.tool_calls()
    assert c[0].status == ToolStatus.OK
    assert c[0].output_features["status_source"] == "returncode"
    assert c[0].output_bytes == len(b"a.py\nSECRET_OUTPUT")  # the output field only
    assert c[1].status == ToolStatus.ERROR
    assert c[1].tool == T.RUN_TESTS
    assert c[2].status == ToolStatus.CANCELLED
    assert c[2].output_features["result_missing"]
    assert st.missing_results == 1


def test_extra_results_and_bad_arguments() -> None:
    msgs = [
        tool("orphan"),
        assistant(call("bash", "{not json", None)),
        tool("x"),
        tool("extra"),
        assistant(call("bash", "", None), call("bash", '"just a string"', None)),
        tool("y"),
        tool("z"),
    ]
    s, st = _parse(open_swe_row("sweagent", messages=msgs, resolved=-1))
    assert st.unmatched_results == 2
    assert st.args_parse_errors == 1
    c = s.tool_calls()
    assert c[0].output_features["args_parse_error"] is True
    assert c[0].call_id == "traj-sweagent-0:0:0"  # generated when the id is missing
    assert c[2].args_canonical == {"_value": "just a string"}
    assert s.outcome == Outcome.UNKNOWN
    assert check_session(s) == []


def test_parse_arguments() -> None:
    assert parse_arguments({"a": 1}) == ({"a": 1}, False)
    assert parse_arguments(None) == ({}, False)
    assert parse_arguments(3) == ({}, True)
    assert parse_arguments("[1]") == ({"_value": [1]}, False)


def test_tool_output_signals() -> None:
    assert tool_output("minisweagent", "not json")[2] == "none"
    assert tool_output("minisweagent", json.dumps({"returncode": 2}))[1] == ToolStatus.ERROR
    assert tool_output("openhands", "no marker") == ("no marker", None, "none")
    assert tool_output("claudecode", "fine")[2] == "none"


def test_detect_repo_root() -> None:
    oh = [
        {
            "role": "assistant",
            "tool_calls": [
                {"function": {"arguments": '{"command": "cd /workspace/a__b__1.0 && ls"}'}}
            ],
        }
    ]
    assert detect_repo_root(oh) == "/workspace/a__b__1.0"
    assert detect_repo_root([{"role": "system", "content": "CWD: /testbed"}]) == "/testbed"
    many = [{"role": "assistant", "tool_calls": [{"function": {"arguments": "{}"}}]}] * 10
    assert detect_repo_root(many) is None


def test_resolved_values() -> None:
    assert _parse(open_swe_row(resolved=0))[0].outcome == Outcome.UNRESOLVED
    assert _parse(open_swe_row(resolved=1))[0].outcome == Outcome.RESOLVED


def test_ingest_parquet_all_scaffolds(tmp_path: Path) -> None:
    paths = []
    for i, sc in enumerate(SCAFFOLDS):
        rows = [open_swe_row(sc, repo=f"o/r{j}", row=j) for j in range(4)]
        paths.append(write_parquet(rows, tmp_path / f"{i}.parquet"))
    out = tmp_path / "o.jsonl"
    st = ingest(paths, out)
    assert st.sessions == 20
    assert st.rows_failed == 0
    assert len(st.repos) == 4
    assert validate_file(out).ok
