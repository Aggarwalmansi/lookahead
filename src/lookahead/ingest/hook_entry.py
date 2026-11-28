"""Claude Code hook entry point: ``lookahead-hook <Event>`` (PRD Section 5.2).

Reads the hook JSON from stdin and appends one line to
``$LOOKAHEAD_HOME/spool/<session_id>.jsonl``. It must never block or modify
the tool call, so it:

* prints nothing on stdout (stdout of ``SessionStart``/``UserPromptSubmit``
  hooks is injected into the model's context) and nothing on stderr;
* always exits 0, whatever goes wrong;
* stores no content: tool inputs, outputs, prompts and errors are reduced to
  sha256 hashes and byte counts.

Standard library only and no package-relative imports, so the installed
command can run it as a plain script under ``python -I -S`` to keep start-up
inside the 30 ms budget.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

SPOOL_VERSION = 1
_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def input_hash(value: Any) -> str:
    """sha256 of a JSON value with sorted keys (key order independent)."""
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _blob(value: Any) -> bytes:
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def build_record(event: str, data: dict[str, Any], wall_ns: int, mono_ns: int) -> dict[str, Any]:
    """Reduce a hook payload to a content-free spool record."""
    rec: dict[str, Any] = {
        "v": SPOOL_VERSION,
        "event": event or str(data.get("hook_event_name", "")),
        "wall_ns": wall_ns,
        "mono_ns": mono_ns,
        "session_id": data.get("session_id"),
    }
    for key in (
        "tool_name",
        "tool_use_id",
        "mcp_server",
        "agent_id",
        "agent_type",
        "permission_mode",
        "duration_ms",
        "is_interrupt",
        "source",
        "reason",
        "trigger",
        "model",
        "stop_hook_active",
    ):
        v = data.get(key)
        if isinstance(v, (str, int, float, bool)):
            rec[key] = v
    if "tool_input" in data:
        rec["tool_input_hash"] = input_hash(data["tool_input"])
    if "tool_response" in data:
        b = _blob(data["tool_response"])
        rec["response_bytes"] = len(b)
        rec["response_sha256"] = hashlib.sha256(b).hexdigest()
    if "error" in data:
        rec["error_bytes"] = len(_blob(data["error"]))
    if isinstance(data.get("prompt"), str):
        rec["prompt_bytes"] = len(data["prompt"].encode("utf-8"))
    calls = data.get("tool_calls")
    if isinstance(calls, list):
        rec["batch"] = [
            {
                "tool_use_id": c.get("tool_use_id"),
                "tool_name": c.get("tool_name"),
                "tool_input_hash": input_hash(c.get("tool_input")),
            }
            for c in calls
            if isinstance(c, dict)
        ]
    return rec


def spool_path(home: Path, session_id: object) -> Path:
    sid = session_id if isinstance(session_id, str) and session_id else "unknown"
    safe = _SAFE.sub("_", sid)[:100].lstrip(".") or "unknown"
    return home / "spool" / f"{safe}.jsonl"


def run(event: str, raw: bytes, home: Path, wall_ns: int, mono_ns: int) -> dict[str, Any] | None:
    """Build and append the spool record. Returns it (for tests)."""
    parse_error = False
    data: dict[str, Any] = {}
    if raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                data = obj
            else:
                parse_error = True
        except ValueError:
            parse_error = True
    rec = build_record(event, data, wall_ns, mono_ns)
    if parse_error:
        rec["parse_error"] = True
    path = spool_path(home, data.get("session_id"))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    line = (json.dumps(rec, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
    return rec


def _home() -> Path:
    env = os.environ.get("LOOKAHEAD_HOME")
    return Path(env).expanduser() if env else Path.home() / ".lookahead"


def main(argv: list[str] | None = None) -> int:
    wall_ns, mono_ns = time.time_ns(), time.monotonic_ns()
    try:
        args = sys.argv if argv is None else argv
        event = args[1] if len(args) > 1 else ""
        raw = sys.stdin.buffer.read()
        run(event, raw, _home(), wall_ns, mono_ns)
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
