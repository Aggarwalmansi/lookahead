"""Synthetic rows shaped like the two public datasets (tests only).

Shapes follow the real schemas inspected on 2026-11-29 (see
``lookahead.ingest.nebius_swe_agent`` / ``open_swe_traces`` docstrings); the
text is made up. Strings containing ``SECRET`` stand for content that must
never reach LTF.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

FOOTER = "\n(Open file: {f})\n(Current directory: /lexicon)\nbash-$"


def ai(thought: str, action: str | None) -> dict[str, Any]:
    text = thought if action is None else f"{thought}\n\n```\n{action}\n```"
    return {"role": "ai", "text": text}


def obs(text: str, open_file: str = "n/a") -> dict[str, Any]:
    return {"role": "user", "text": text + FOOTER.format(f=open_file)}


def nebius_row(
    instance_id: str = "AnalogJ__lexicon-336",
    target: bool = True,
    trajectory: list[dict[str, Any]] | None = None,
    file: str = "data/train-00000-of-00012.parquet",
    row: int = 0,
) -> dict[str, Any]:
    traj = trajectory or [
        {"role": "system", "text": ""},
        {"role": "user", "text": "ISSUE SECRET_PROMPT text"},
        ai("Reproduce first.", "python reproduce.py"),
        obs("Traceback (most recent call last):\nSECRET_OUTPUT_1"),
        ai("Find the file.", 'find_file "memset.py"'),
        obs("Found 1 matches:\n/lexicon/lexicon/providers/memset.py"),
        ai("Open it.", "open lexicon/providers/memset.py 20"),
        obs(
            "[File: memset.py (90 lines total)]\nSECRET_FILE_BODY",
            "/lexicon/lexicon/providers/memset.py",
        ),
        ai("Scroll.", "goto 40"),
        obs("more SECRET_FILE_BODY", "/lexicon/lexicon/providers/memset.py"),
        ai("Fix.", "edit 20:21\n    SECRET_EDIT_BODY = 1\nend_of_edit"),
        obs("File updated.", "/lexicon/lexicon/providers/memset.py"),
        ai("Run tests.", "pytest tests/test_memset.py -x"),
        obs("1 failed, 2 passed\nSECRET_OUTPUT_2", "/lexicon/lexicon/providers/memset.py"),
        ai("Hmm, no block here.", None),
        obs("Your output was not formatted correctly."),
        ai("Done.", "submit"),
        obs("diff --git a/x b/x"),
    ]
    return {
        "instance_id": instance_id,
        "model_name": "swe-agent-llama-70b",
        "target": target,
        "exit_status": "submitted",
        "trajectory": traj,
        "_file": file,
        "_row": row,
        "_revision": "rev-nebius",
    }


def call(name: str, args: dict[str, Any] | str, cid: str | None = None) -> dict[str, Any]:
    arguments = args if isinstance(args, str) else json.dumps(args)
    return {"id": cid, "function": {"name": name, "arguments": arguments}}


def assistant(*calls: dict[str, Any], content: str = "") -> dict[str, Any]:
    return {"role": "assistant", "content": content, "tool_calls": list(calls) or None}


def tool(content: str) -> dict[str, Any]:
    return {"role": "tool", "content": content, "tool_calls": None}


SCAFFOLD_MESSAGES: dict[str, list[dict[str, Any]]] = {
    "sweagent": [
        assistant(call("bash", {"command": "ls /testbed"}, "c1")),
        tool("OBSERVATION:\nsetup.py\nSECRET_OUTPUT"),
        assistant(call("str_replace_editor", {"command": "view", "path": "/testbed/a.py"}, "c2")),
        tool("OBSERVATION:\n1\tSECRET_FILE_BODY"),
        assistant(
            call(
                "str_replace_editor",
                {
                    "command": "str_replace",
                    "path": "/testbed/a.py",
                    "old_str": "SECRET_OLD",
                    "new_str": "SECRET_NEW",
                },
                "c3",
            )
        ),
        tool("OBSERVATION:\nedited"),
        assistant(call("submit", {}, "c4")),
        tool("OBSERVATION:\ndiff"),
    ],
    "openhands": [
        assistant(call("execute_bash", {"command": "cd /workspace/o__r__1.0 && pytest -q"}, "h1")),
        tool("1 failed\nSECRET_OUTPUT\n[Command finished with exit code 1]"),
        assistant(call("execute_bash", {"command": "ls"}, "h2")),
        tool("a.py\n[Command finished with exit code 0]"),
        assistant(call("think", {"thought": "SECRET_THOUGHT"}, "h3")),
        tool("Your thought has been logged."),
        assistant(call("finish", {"message": "done"}, "h4")),
        tool("ok"),
    ],
    "claudecode": [
        assistant(
            call("Bash", {"command": "git log -3", "description": "SECRET_DESC"}, "k1"),
            call("Read", {"file_path": "/testbed/a.py"}, "k2"),
        ),
        tool("abc123 commit"),
        tool("1\tSECRET_FILE_BODY"),
        assistant(
            call(
                "Edit",
                {
                    "file_path": "/testbed/a.py",
                    "old_string": "SECRET_OLD",
                    "new_string": "SECRET_NEW",
                },
                "k3",
            )
        ),
        tool("<tool_use_error>String to replace not found</tool_use_error>"),
        assistant(call("Grep", {"pattern": "def x", "path": "/testbed"}, "k4")),
        tool("a.py:1"),
        assistant(content="All done."),
    ],
    "opencode": [
        assistant(
            call("bash", {"command": "ls", "workdir": "/testbed"}, "o1"),
            call("read", {"filePath": "/testbed/a.py"}, "o2"),
        ),
        tool("a.py"),
        tool("SECRET_FILE_BODY"),
        assistant(
            call(
                "edit",
                {"filePath": "/testbed/a.py", "oldString": "SECRET_OLD", "newString": "SECRET_NEW"},
                "o3",
            )
        ),
        tool("ok"),
        assistant(call("frobnicate", {"x": 1}, "o4")),
        tool("unknown tool"),
        assistant(content="Fixed."),
    ],
    "minisweagent": [
        assistant(
            call("bash", {"command": "cd /testbed && ls"}, "m1"),
            call("bash", {"command": "python -m pytest -q"}, "m2"),
        ),
        tool(json.dumps({"returncode": 0, "output": "a.py\nSECRET_OUTPUT"})),
        tool(json.dumps({"returncode": 1, "output": "1 failed"})),
        assistant(call("bash", {"command": "cat a.py"}, "m3")),
        # no tool message: the trajectory ended before the result
    ],
}


def open_swe_row(
    scaffold: str = "sweagent",
    repo: str = "Owner/Repo",
    resolved: int = 1,
    messages: list[dict[str, Any]] | None = None,
    model_dir: str = "qwen38_flash_next",
    row: int = 0,
) -> dict[str, Any]:
    system = "You are a helpful agent. CWD: /testbed" if scaffold != "openhands" else "OpenHands"
    msgs = [
        {"role": "system", "content": system, "tool_calls": None},
        {"role": "user", "content": "ISSUE SECRET_PROMPT", "tool_calls": None},
        *(messages if messages is not None else SCAFFOLD_MESSAGES[scaffold]),
    ]
    return {
        "instance_id": f"{repo.replace('/', '_')}_pr1",
        "repo": repo,
        "license": "MIT",
        "language": "Python",
        "trajectory_id": f"traj-{scaffold}-{row}",
        "messages": msgs,
        "resolved": resolved,
        "metadata": {
            "category": "bug-fix",
            "teacher_model": {"name": "Qwen3.8-Flash-Next", "reasoning_effort": "xhigh"},
        },
        "hf_dataset_name": "AweAI-Team/Scale-SWE",
        "_file": f"data/{scaffold}/{model_dir}/scale-swe/train-00000-of-00007.parquet",
        "_row": row,
        "_revision": "rev-open-swe",
    }


def write_parquet(
    rows: list[dict[str, Any]], path: Path, row_group_size: int | None = None
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), path, row_group_size=row_group_size)
    return path
