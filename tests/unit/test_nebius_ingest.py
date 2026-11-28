from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lookahead.ingest.dataset_common import (
    DatasetIngestStats,
    github_repo_id,
    ingest_files,
    iter_parquet_rows,
)
from lookahead.ingest.nebius_swe_agent import (
    extract_action,
    ingest,
    parse_action,
    parse_row,
    repo_from_instance,
    split_footer,
)
from lookahead.ltf.io import read_sessions
from lookahead.ltf.schema import CanonicalTool as T
from lookahead.ltf.schema import (
    EventKind,
    Outcome,
    Source,
    TimingQuality,
    ToolStatus,
)
from lookahead.ltf.validate import check_session, validate_file
from tests.dataset_rows import nebius_row, write_parquet


def test_repo_from_instance() -> None:
    assert repo_from_instance("AnalogJ__lexicon-336") == "AnalogJ/lexicon"
    assert repo_from_instance("pydata__xarray-dev-4001") == "pydata/xarray-dev"
    assert repo_from_instance("garbage") is None


def test_extract_action_takes_last_block() -> None:
    assert extract_action("a\n```\nls -F\n```\nb\n```bash\npwd\n```") == "pwd"
    assert extract_action("no block") is None
    assert extract_action("```\n\n```") is None


def test_split_footer() -> None:
    text, f, cwd = split_footer("out\n(Open file: /r/a.py)\n(Current directory: /r)\nbash-$")
    assert (text, f, cwd) == ("out", "/r/a.py", "/r")
    assert split_footer("x\n(Open file: n/a)\n(Current directory: /r)\nbash-$")[1] is None
    assert split_footer("plain") == ("plain", None, None)


@pytest.mark.parametrize(
    ("action", "tool_raw", "args"),
    [
        ("open a.py 20", "open", {"command": "open", "path": "a.py", "line": "20"}),
        ("open a.py", "open", {"command": "open", "path": "a.py"}),
        ("goto 40", "goto", {"command": "goto", "line": "40", "path": "/r/o.py"}),
        ("scroll_down", "scroll_down", {"command": "scroll_down", "path": "/r/o.py"}),
        ("create new.py", "create", {"command": "create", "path": "new.py"}),
        (
            'search_dir "foo bar" src',
            "search_dir",
            {"command": "search_dir", "term": "foo bar", "path": "src"},
        ),
        (
            "search_file foo",
            "search_file",
            {"command": "search_file", "term": "foo", "path": "/r/o.py"},
        ),
        ("find_file x.py", "find_file", {"command": "find_file", "name": "x.py"}),
        ("submit", "submit", {"command": "submit"}),
        ("ls -la && cat x", "bash", {"command": "ls -la && cat x"}),
    ],
)
def test_parse_action(action: str, tool_raw: str, args: dict[str, Any]) -> None:
    got_raw, got_args, bad = parse_action(action, "/r/o.py")
    assert (got_raw, got_args, bad) == (tool_raw, args, False)


def test_parse_action_edit_body_and_bad_quotes() -> None:
    raw, args, bad = parse_action("edit 1:2\n  x = 1\nend_of_edit", "/r/a.py")
    assert raw == "edit"
    assert args["body"] == "  x = 1\n"
    assert args["range"] == "1:2"
    raw, args, bad = parse_action('search_dir "unterminated', None)
    assert raw == "search_dir"
    assert bad


def _parse(row: dict[str, Any]) -> tuple[Any, DatasetIngestStats]:
    st = DatasetIngestStats()
    return parse_row(row, st), st


def test_parse_row_structure() -> None:
    s, st = _parse(nebius_row())
    assert s.source == Source.NEBIUS_SWE_AGENT
    assert s.agent == "swe-agent"
    assert s.timing_quality == TimingQuality.NONE
    assert s.licence == "CC-BY-4.0"
    assert s.outcome == Outcome.RESOLVED
    assert s.repo_id == github_repo_id("analogj/lexicon")
    assert s.task_id == "AnalogJ__lexicon-336"
    assert len(s.steps) == 8
    assert st.no_action_turns == 1
    tools = [c.tool for c in s.tool_calls()]
    assert tools == [
        T.RUN_SHELL_WRITE,
        T.SEARCH_FILES,
        T.READ_FILE,
        T.READ_FILE,
        T.EDIT_FILE,
        T.RUN_TESTS,
        T.SUBMIT,
    ]
    assert all(c.status == ToolStatus.OK for c in s.tool_calls())
    assert all(c.output_features["status_source"] == "none" for c in s.tool_calls())
    assert st.missing_results == 0
    assert st.unmatched_results == 1
    assert [e.kind for e in s.events] == [EventKind.USER_PROMPT]
    assert check_session(s) == []
    # goto carries the file opened by the previous observation, canonicalised
    goto = s.tool_calls()[3]
    assert goto.args_canonical == {
        "command": "goto",
        "line": "40",
        "path": "lexicon/providers/memset.py",
    }
    assert s.meta["file"] == "data/train-00000-of-00012.parquet"
    assert s.meta["row"] == 0


def test_parse_row_no_content() -> None:
    s, _ = _parse(nebius_row())
    assert "SECRET" not in s.model_dump_json()


def test_footer_not_hashed_and_outcome_false() -> None:
    a, _ = _parse(nebius_row(target=False))
    assert a.outcome == Outcome.UNRESOLVED
    first = a.tool_calls()[0]
    want = len(b"Traceback (most recent call last):\nSECRET_OUTPUT_1")
    assert first.output_bytes == want
    assert first.output_features["has_traceback"] is True
    tests = a.tool_calls()[5]
    assert tests.output_features["test_failed"] is True


def test_session_ids_stable_and_distinct() -> None:
    a, _ = _parse(nebius_row(row=1))
    b, _ = _parse(nebius_row(row=1))
    c, _ = _parse(nebius_row(row=2))
    assert a.session_id == b.session_id != c.session_id


def test_missing_result_and_unparsed_repo() -> None:
    traj = [
        {"role": "user", "text": "issue"},
        {"role": "ai", "text": "```\nls\n```"},
        {"role": "ai", "text": "```\npwd\n```"},
    ]
    s, st = _parse(nebius_row(instance_id="weird", target=None, trajectory=traj))  # type: ignore[arg-type]
    assert st.missing_results == 2
    assert all(c.status == ToolStatus.CANCELLED for c in s.tool_calls())
    assert s.outcome == Outcome.UNKNOWN
    assert s.meta["repo_parsed"] is False
    assert check_session(s) == []


def test_ingest_parquet_end_to_end(tmp_path: Path) -> None:
    rows = [nebius_row(row=i, instance_id=f"o{i % 3}__r-{i}") for i in range(10)]
    p = write_parquet(rows, tmp_path / "raw" / "a.parquet", row_group_size=4)
    assert len(list(iter_parquet_rows(p, batch_size=3))) == 10
    out = tmp_path / "out.jsonl"
    st = ingest([p], out)
    assert st.sessions == 10
    assert st.rows_failed == 0
    assert len(st.repos) == 3
    assert st.tool_calls == 70
    assert validate_file(out).ok
    assert len(read_sessions(out)) == 10
    assert ingest([p], out, limit=4).sessions == 4  # overwrites, honours limit


def test_ingest_is_tolerant(tmp_path: Path) -> None:
    p = write_parquet([nebius_row(row=i) for i in range(3)], tmp_path / "a.parquet")

    def boom(row: dict[str, Any], st: DatasetIngestStats) -> Any:
        if row["_row"] == 1:
            raise KeyError("bad row")
        return parse_row(row, st)

    st = ingest_files([p], tmp_path / "o.jsonl", boom)
    assert st.sessions == 2
    assert st.rows_failed == 1
    assert st.errors["KeyError"] == 1
    assert st.to_json()["rows_failed"] == 1
