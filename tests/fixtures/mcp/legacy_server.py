"""A handshake-only MCP upstream (2025-11-25), written against the raw wire.

It knows ``initialize``, ``notifications/initialized``, ``tools/list``,
``tools/call`` (one tool, ``echo``) and ``ping``. Anything else, including
``server/discover``, gets -32601, as a pre-2026 server would answer. The
gateway must fall back to the handshake for it (ADR 0032).
"""

from __future__ import annotations

import json
import sys

ECHO = {
    "name": "echo",
    "description": "Return the text.",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}


def reply(msg_id: object, result: object = None, error: object = None) -> None:
    out = {"jsonrpc": "2.0", "id": msg_id}
    out["error" if error is not None else "result"] = error if error is not None else result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        method, msg_id = msg.get("method"), msg.get("id")
        if msg_id is None:  # a notification
            continue
        if method == "initialize":
            reply(
                msg_id,
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "legacy", "version": "1"},
                },
            )
        elif method == "tools/list":
            reply(msg_id, {"tools": [ECHO]})
        elif method == "tools/call" and msg["params"]["name"] == "echo":
            text = msg["params"].get("arguments", {}).get("text", "")
            reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        elif method == "ping":
            reply(msg_id, {})
        else:
            reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


if __name__ == "__main__":
    main()
