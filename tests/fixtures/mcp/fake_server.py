"""A controllable MCP upstream for gateway tests, built on the SDK's MCPServer.

It serves both protocol eras (2026-07-28 and the 2025-11-25 handshake).

Tools: echo, slow(ms), fail (tool error), crash (the process exits),
bump (a non-idempotent counter), env(name), add_tool (registers a tool and
announces the change: a listen-stream event for 2026-07-28 clients,
notifications/tools/list_changed for handshake-era ones), confirm(item)
(a 2026-07-28 multi round-trip: the first call answers input_required).
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import InputRequiredResult, ToolAnnotations
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

app = MCPServer("fake")
RO = ToolAnnotations(read_only_hint=True, open_world_hint=False)
COUNT = {"n": 0}


@app.tool(annotations=RO)
def echo(text: str) -> str:
    """Return the text."""
    return text


@app.tool(annotations=RO)
async def slow(ms: int) -> str:
    """Sleep, then answer."""
    await asyncio.sleep(ms / 1000)
    return f"slept {ms}"


@app.tool()
def fail(message: str) -> str:
    """Always a tool error (a deliberate ToolError, so its text reaches the client)."""
    raise ToolError(message)


@app.tool()
def crash() -> str:
    """The server process dies."""
    sys.stdout.flush()
    os._exit(3)


@app.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=False))
def bump() -> int:
    """Increment a counter."""
    COUNT["n"] += 1
    return COUNT["n"]


@app.tool(annotations=RO)
def env(name: str) -> str:
    """An environment variable of the server process."""
    return os.environ.get(name, "<unset>")


@app.tool()
async def add_tool(name: str, ctx: Context) -> str:
    """Register a new tool and notify the client."""

    def extra() -> str:
        return f"I am {name}"

    app.add_tool(extra, name=name, description="added at runtime")
    if ctx.protocol_version in MODERN_PROTOCOL_VERSIONS:
        await ctx.notify_tools_changed()
    else:
        await ctx.session.send_tool_list_changed()
    return "added"


@app.tool(annotations=RO)
def confirm(item: str, ctx: Context) -> str | InputRequiredResult:
    """Ask for a second round before answering (2026-07-28 MRTR)."""
    if ctx.request_state is None:
        return InputRequiredResult(request_state=f"round2:{item}")
    return f"confirmed {item} after {ctx.request_state}"


if __name__ == "__main__":
    app.run("stdio")
