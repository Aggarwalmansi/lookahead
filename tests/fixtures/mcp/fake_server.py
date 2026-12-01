"""A controllable MCP upstream for gateway tests, built on the SDK's FastMCP.

Tools: echo, slow(ms), fail (tool error), crash (the process exits),
bump (a non-idempotent counter), env(name), add_tool (registers a tool and
sends notifications/tools/list_changed).
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

app = FastMCP("fake")
RO = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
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
    """Always a tool error."""
    raise ValueError(message)


@app.tool()
def crash() -> str:
    """The server process dies."""
    sys.stdout.flush()
    os._exit(3)


@app.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
def bump() -> int:
    """Increment a counter."""
    COUNT["n"] += 1
    return COUNT["n"]


@app.tool(annotations=RO)
def env(name: str) -> str:
    """An environment variable of the server process."""
    return os.environ.get(name, "<unset>")


@app.tool()
async def add_tool(name: str, ctx: Context) -> str:  # type: ignore[type-arg]
    """Register a new tool and notify the client."""

    def extra() -> str:
        return f"I am {name}"

    app.add_tool(extra, name=name, description="added at runtime")
    await ctx.session.send_tool_list_changed()
    return "added"


if __name__ == "__main__":
    app.run("stdio")
