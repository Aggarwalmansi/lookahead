"""Generate the hand-built synthetic Claude Code fixture (no real data).

uv run python tests/fixtures/claude_code/make_synthetic.py
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent / "synthetic" / "-work-repo"
SID = "11111111-2222-4333-8444-555555555555"
CWD = "/work/repo"
V = "2.1.330"


def ts(sec: float) -> str:
    m, s = divmod(sec, 60)
    return f"2026-01-01T10:{int(m):02d}:{s:06.3f}Z"


def usage(i: int, cr: int, cw: int, o: int) -> dict[str, int]:
    return {
        "input_tokens": i,
        "cache_read_input_tokens": cr,
        "cache_creation_input_tokens": cw,
        "output_tokens": o,
    }


def asst(
    mid: str,
    block: dict,
    t: float,
    u: dict,
    stop: str = "tool_use",
    ref: str | None = None,
    **extra: object,
) -> dict:
    r = {
        "type": "assistant",
        "sessionId": SID,
        "cwd": CWD,
        "version": V,
        "isSidechain": False,
        "timestamp": ts(t),
        "message": {
            "id": mid,
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "stop_reason": stop,
            "usage": u,
            "content": [block],
        },
    }
    if ref:
        r["requestRef"] = ref
    r.update(extra)
    return r


def tool_use(tid: str, name: str, inp: dict) -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def result(tid: str, content: object, t: float, is_error: bool = False, **extra: object) -> dict:
    r = {
        "type": "user",
        "sessionId": SID,
        "cwd": CWD,
        "version": V,
        "isSidechain": False,
        "timestamp": ts(t),
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tid,
                    "content": content,
                    "is_error": is_error,
                }
            ],
        },
    }
    r.update(extra)
    return r


def prompt(text: str, t: float, source: str | None, **extra: object) -> dict:
    r = {
        "type": "user",
        "sessionId": SID,
        "cwd": CWD,
        "version": V,
        "isSidechain": False,
        "timestamp": ts(t),
        "message": {"role": "user", "content": text},
    }
    if source:
        r["promptSource"] = source
    r.update(extra)
    return r


u1, u2, u3 = usage(10, 1000, 200, 50), usage(5, 1200, 30, 40), usage(3, 1300, 0, 20)
records: list[object] = [
    {"type": "queue-operation", "sessionId": SID, "operation": "enqueue"},
    prompt("fix the bug", 0.0, "sdk"),
    {"type": "api-request", "id": "req-1", "sessionId": SID, "timestamp": ts(0.1)},
    asst("msg_1", {"type": "thinking", "thinking": "hmm"}, 2.0, u1, ref="req-1"),
    asst(
        "msg_1",
        tool_use("tu_1", "Read", {"file_path": "/work/repo/src/a.py"}),
        2.5,
        u1,
        ref="req-1",
    ),
    asst(
        "msg_1", tool_use("tu_2", "Grep", {"pattern": "foo", "path": "src"}), 2.6, u1, ref="req-1"
    ),
    result("tu_1", 'Traceback (most recent call last):\n  File "src/a.py", line 3\n', 3.0),
    result("tu_2", [{"type": "text", "text": "src/b.py:1:foo\nsrc/c.py:2:foo"}], 3.1),
    "{not json",
    asst(
        "msg_2",
        tool_use("tu_3", "Bash", {"command": "pytest   tests/", "description": "run"}),
        5.0,
        u2,
    ),
    result("tu_3", "=== 1 failed, 2 passed in 0.3s ===", 9.0, is_error=True),
    asst(
        "msg_3",
        tool_use("tu_4", "Edit", {"file_path": "src/a.py", "old_string": "a", "new_string": "b"}),
        11.0,
        u2,
    ),
    result(
        "tu_4",
        "Permission denied by auto mode",
        11.5,
        is_error=True,
        toolDenialKind="automode-blocked",
        permissionDecision={"decision": "reject", "source": "config"},
    ),
    asst("msg_4", tool_use("tu_5", "Bash", {"command": "sleep 100"}), 12.0, u2),
    result(
        "tu_5",
        "Interrupted by user",
        20.0,
        toolUseResult={"interrupted": True},
        permissionDecision={"decision": "accept", "source": "user_temporary"},
    ),
    {"type": "system", "subtype": "compact_boundary", "sessionId": SID, "timestamp": ts(21.0)},
    prompt("summary of earlier conversation", 21.5, None, isCompactSummary=True),
    prompt("<meta>", 22.0, None, isMeta=True),
    {"type": "some-future-thing", "sessionId": SID},
    prompt("task finished notification", 30.0, "system"),
    asst(
        "msg_5",
        tool_use(
            "tu_6",
            "Agent",
            {"description": "explore", "prompt": "look", "subagent_type": "Explore"},
        ),
        31.0,
        u3,
    ),
    result("tu_6", "subagent report", 50.0, toolUseResult={"agentId": "abc123"}),
    asst("msg_6", tool_use("tu_7", "mcp__github__get_issue", {"issue": 1}), 51.0, u3),
    result("tu_orphan", "nobody asked", 52.0),
    asst("msg_7", {"type": "text", "text": "done"}, 53.0, u3, stop="end_turn"),
]

sub: list[object] = [
    {
        "type": "user",
        "sessionId": SID,
        "agentId": "abc123",
        "isSidechain": True,
        "cwd": CWD,
        "version": V,
        "timestamp": ts(31.5),
        "message": {"role": "user", "content": "look"},
    },
    {
        "type": "assistant",
        "sessionId": SID,
        "agentId": "abc123",
        "isSidechain": True,
        "cwd": CWD,
        "version": V,
        "timestamp": ts(33.0),
        "message": {
            "id": "msg_s1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "stop_reason": "tool_use",
            "usage": usage(7, 0, 500, 9),
            "content": [tool_use("tus_1", "Read", {"file_path": "src/a.py"})],
        },
    },
    {
        "type": "user",
        "sessionId": SID,
        "agentId": "abc123",
        "isSidechain": True,
        "cwd": CWD,
        "version": V,
        "timestamp": ts(34.0),
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "tus_1", "content": "x = 1"}],
        },
    },
]


def dump(path: Path, recs: list[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for r in recs:
            f.write((r if isinstance(r, str) else json.dumps(r, separators=(",", ":"))) + "\n")


if __name__ == "__main__":
    dump(HERE / f"{SID}.jsonl", records)
    dump(HERE / SID / "subagents" / "agent-abc123.jsonl", sub)
