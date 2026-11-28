"""Redaction: fixtures from real logs carry no content (PRD 5.1, 16.2)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from lookahead.ingest.redact import REDACTED_CWD, Redactor, redact_file
from lookahead.ltf.vocab import classify_shell

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "claude_code" / "projects"
REAL = sorted(FIX.glob("*/*.jsonl"))

ALLOWED_TOP = {
    "type",
    "uuid",
    "parentUuid",
    "logicalParentUuid",
    "sessionId",
    "isSidechain",
    "isMeta",
    "isCompactSummary",
    "agentId",
    "version",
    "promptSource",
    "requestRef",
    "subtype",
    "toolDenialKind",
    "toolUseID",
    "timestamp",
    "cwd",
    "permissionDecision",
    "message",
    "toolUseResult",
    "id",
}
TEXT_RE = re.compile(r"^x*$")
STANDIN_RE = re.compile(r"^r_[0-9a-f]{10}$")


def walk_strings(o: object, key: str | None = None):  # type: ignore[no-untyped-def]
    if isinstance(o, str):
        yield key, o
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from walk_strings(v, k)
    elif isinstance(o, list):
        for v in o:
            yield from walk_strings(v, key)


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.parent.name)
def test_committed_fixture_has_no_content(path: Path) -> None:
    text = path.read_text()
    assert "/Users/" not in text
    assert "/home/" not in text
    for line in text.splitlines():
        r = json.loads(line)
        assert set(r) <= ALLOWED_TOP, set(r) - ALLOWED_TOP
        if "cwd" in r:
            assert r["cwd"] == REDACTED_CWD
        m = r.get("message")
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, str):
            assert TEXT_RE.match(content)
        for b in content if isinstance(content, list) else []:
            if b.get("type") in ("text", "thinking"):
                assert TEXT_RE.match(b.get("text", b.get("thinking", "")))
            elif b.get("type") == "tool_result":
                c = b["content"]
                if isinstance(c, str):
                    assert TEXT_RE.match(c)
                else:
                    assert all(TEXT_RE.match(x.get("text", "")) for x in c)
            elif b.get("type") == "tool_use":
                for k, v in walk_strings(b["input"]):
                    ok = (
                        STANDIN_RE.match(v)
                        or TEXT_RE.match(v)
                        or "f_" in v  # path stand-in
                        or (k == "command" and re.search(r"[0-9a-f]{10}", v))
                    )
                    assert ok, (k, v)


@pytest.mark.parametrize(
    "cmd",
    [
        "pytest -q",
        "make",
        "ruff check .",
        "git status",
        "git push",
        "ls -la",
        "rm -rf x",
        "npm test",
        "cat a > b",
        "uv run pytest tests/x.py",
    ],
)
def test_command_standin_keeps_vocab_class(cmd: str) -> None:
    red = Redactor(key=b"k")
    out = red.command(cmd)
    assert classify_shell(out).tool == classify_shell(cmd).tool
    assert out != cmd


def test_standins_preserve_equality_and_use_secret_key() -> None:
    a, b = Redactor(key=b"k1"), Redactor(key=b"k2")
    assert a.value("pattern", "foo", "Grep") == a.value("pattern", "foo", "Grep")
    assert a.value("pattern", "foo", "Grep") != a.value("pattern", "bar", "Grep")
    assert a.value("pattern", "foo", "Grep") != b.value("pattern", "foo", "Grep")
    a.cwd = "/home/u/repo"
    assert a.path("/home/u/repo/src/a.py").startswith(REDACTED_CWD + "/f_")
    assert a.path("/home/u/repo/src/a.py").endswith(".py")
    assert a.path("/etc/hosts").startswith("/redacted/external/")
    assert a.path("rel/x.txt").endswith(".txt")
    assert a.value("description", "secret label", "Bash") == "x" * len("secret label")
    assert a.value("n", 5, "Read") == 5
    foo = "r_" + a.h("foo")
    assert a.value(None, ["foo", {"k": "foo"}], "X") == [foo, {"k": foo}]


def test_redact_file_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "in.jsonl"
    recs = [
        {
            "type": "user",
            "timestamp": "2025-05-05T12:00:00.000Z",
            "cwd": "/home/u/repo",
            "sessionId": "s",
            "message": {"role": "user", "content": "my secret prompt"},
            "gitBranch": "secret-branch",
        },
        {
            "type": "assistant",
            "timestamp": "2025-05-05T12:00:02.500Z",
            "requestRef": "r1",
            "message": {
                "id": "m1",
                "model": "claude-x",
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 3, "output_tokens": 4, "service_tier": "s"},
                "content": [
                    {"type": "thinking", "thinking": "secret", "signature": "sig"},
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {"command": "pytest secret_test.py", "description": "d"},
                    },
                ],
            },
        },
        {
            "type": "user",
            "timestamp": "2025-05-05T12:00:03Z",
            "permissionDecision": {"decision": "accept", "source": "config", "rule": "secret"},
            "toolUseResult": {"stdout": "secret", "interrupted": False},
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "is_error": False,
                        "content": [
                            {"type": "text", "text": "secret out"},
                            {"type": "image", "source": "b64"},
                        ],
                    }
                ],
            },
        },
        {
            "type": "api-request",
            "id": "r1",
            "timestamp": "2025-05-05T12:00:01Z",
            "params": {"secret": 1},
        },
        {"type": "custom-title", "customTitle": "secret title", "sessionId": "s"},
        {
            "type": "system",
            "subtype": "compact_boundary",
            "content": "secret",
            "timestamp": "2025-05-05T12:00:04Z",
        },
        {"type": "attachment", "attachment": {"secret": 1}, "timestamp": "2025-05-05T12:00:05Z"},
        {"no_type": True},
    ]
    src.write_text("\n".join(json.dumps(r) for r in recs) + "\n\n{bad\n[1]\n")
    dst = tmp_path / "out.jsonl"
    n = redact_file(src, dst, key=b"k")
    out = [json.loads(line) for line in dst.read_text().splitlines()]
    assert n == len(out) == 7
    assert "secret" not in dst.read_text()
    assert out[0]["timestamp"] == "2026-01-01T00:00:00.000Z"
    assert out[1]["timestamp"] == "2026-01-01T00:00:02.500Z"
    assert out[1]["message"]["usage"] == {"input_tokens": 3, "output_tokens": 4}
    assert classify_shell(out[1]["message"]["content"][1]["input"]["command"]).tool.value == (
        "run_tests"
    )
    assert out[2]["permissionDecision"] == {"decision": "accept", "source": "config"}
    assert out[2]["toolUseResult"] == {"interrupted": False}
    assert out[2]["message"]["content"][0]["content"] == [
        {"type": "text", "text": "x" * 10},
        {"type": "image"},
    ]
    assert out[3] == {"type": "api-request", "id": "r1", "timestamp": "2026-01-01T00:00:01.000Z"}
    assert out[4] == {"type": "custom-title", "sessionId": "s"}
