from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from lookahead.ingest import hook_entry
from lookahead.ingest.hook_entry import build_record, main, run, spool_path


def spool_lines(home: Path) -> list[dict]:
    out = []
    for p in sorted((home / "spool").glob("*.jsonl")):
        out += [json.loads(line) for line in p.read_text().splitlines()]
    return out


PRE = {
    "session_id": "sess-1",
    "transcript_path": "/secret/path.jsonl",
    "cwd": "/secret/repo",
    "hook_event_name": "PreToolUse",
    "permission_mode": "default",
    "tool_name": "Bash",
    "tool_input": {"command": "cat /secret/file"},
    "tool_use_id": "toolu_1",
}


def test_pre_tool_use_record_has_no_content(tmp_path: Path) -> None:
    rec = run("PreToolUse", json.dumps(PRE).encode(), tmp_path, wall_ns=5, mono_ns=7)
    assert rec is not None
    assert rec["event"] == "PreToolUse"
    assert (rec["wall_ns"], rec["mono_ns"]) == (5, 7)
    assert rec["session_id"] == "sess-1"
    assert rec["tool_name"] == "Bash"
    assert rec["tool_use_id"] == "toolu_1"
    assert rec["permission_mode"] == "default"
    assert len(rec["tool_input_hash"]) == 64
    text = (tmp_path / "spool" / "sess-1.jsonl").read_text()
    assert "secret" not in text
    assert json.loads(text) == rec


def test_tool_input_hash_is_key_order_independent() -> None:
    a = build_record("PreToolUse", {**PRE, "tool_input": {"a": 1, "b": 2}}, 0, 0)
    b = build_record("PreToolUse", {**PRE, "tool_input": {"b": 2, "a": 1}}, 0, 0)
    assert a["tool_input_hash"] == b["tool_input_hash"]


def test_post_failure_prompt_batch_records(tmp_path: Path) -> None:
    post = {
        **PRE,
        "hook_event_name": "PostToolUse",
        "tool_response": {"stdout": "secret out"},
        "duration_ms": 120,
    }
    rec = build_record("PostToolUse", post, 1, 1)
    assert rec["duration_ms"] == 120
    assert rec["response_bytes"] > 0
    assert len(rec["response_sha256"]) == 64
    assert "secret" not in json.dumps(rec)

    fail = {**PRE, "error": "boom secret", "is_interrupt": True, "duration_ms": 3}
    rec = build_record("PostToolUseFailure", fail, 1, 1)
    assert rec["is_interrupt"] is True
    assert rec["error_bytes"] == len("boom secret")

    rec = build_record("UserPromptSubmit", {"session_id": "s", "prompt": "secret prompt"}, 1, 1)
    assert rec["prompt_bytes"] == len("secret prompt")
    assert "secret" not in json.dumps(rec)

    batch = {
        "session_id": "s",
        "tool_calls": [
            {
                "tool_name": "Read",
                "tool_input": {"file_path": "x"},
                "tool_use_id": "t1",
                "tool_response": "secret",
            },
            {"tool_name": "Grep", "tool_input": {}, "tool_use_id": "t2"},
        ],
    }
    rec = build_record("PostToolBatch", batch, 1, 1)
    assert [b["tool_use_id"] for b in rec["batch"]] == ["t1", "t2"]
    assert "secret" not in json.dumps(rec)

    rec = build_record("SessionStart", {"session_id": "s", "source": "startup", "model": "m"}, 1, 1)
    assert (rec["source"], rec["model"]) == ("startup", "m")
    rec = build_record("SessionEnd", {"session_id": "s", "reason": "other"}, 1, 1)
    assert rec["reason"] == "other"
    rec = build_record(
        "SubagentStop", {"session_id": "s", "agent_id": "a1", "agent_type": "x"}, 1, 1
    )
    assert rec["agent_id"] == "a1"


def test_event_name_falls_back_to_payload() -> None:
    assert build_record("", {"hook_event_name": "Stop"}, 0, 0)["event"] == "Stop"


@pytest.mark.parametrize("sid", ["../../etc/passwd", "a/b", "", "x" * 500, None, 5])
def test_session_id_cannot_escape_spool(tmp_path: Path, sid: object) -> None:
    p = spool_path(tmp_path, sid)
    assert p.parent == tmp_path / "spool"
    assert "/" not in p.name
    assert len(p.name) < 140


def test_bad_stdin_still_recorded(tmp_path: Path) -> None:
    rec = run("PreToolUse", b"{not json", tmp_path, 1, 1)
    assert rec is not None
    assert rec["parse_error"] is True
    assert spool_lines(tmp_path)[0]["parse_error"] is True
    assert run("Stop", b"", tmp_path, 1, 1) is not None


def test_main_never_fails_or_prints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "home-is-a-file"
    blocker.write_text("")
    monkeypatch.setenv("LOOKAHEAD_HOME", str(blocker))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(PRE).encode())))
    assert main(["lookahead-hook", "PreToolUse"]) == 0
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == ""


def test_main_writes_to_lookahead_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOOKAHEAD_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(PRE).encode())))
    assert main(["lookahead-hook", "PreToolUse"]) == 0
    assert spool_lines(tmp_path)[0]["tool_use_id"] == "toolu_1"


def test_standalone_script_runs_isolated(tmp_path: Path) -> None:
    """The installed command is ``python -I -S hook_entry.py EVENT``."""
    proc = subprocess.run(
        [sys.executable, "-I", "-S", hook_entry.__file__, "PreToolUse"],
        input=json.dumps(PRE).encode(),
        capture_output=True,
        env={"LOOKAHEAD_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == b""
    assert spool_lines(tmp_path)[0]["event"] == "PreToolUse"
