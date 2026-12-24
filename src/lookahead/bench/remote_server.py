"""A slow, read-only MCP server over fixed content (``docs/REMOTE_EXPERIMENT_DESIGN.md``).

Run as a stdio process: ``python -m lookahead.bench.remote_server --delay fixed:1``.
Tools: ``get_issue(number)``, ``read_doc(path)``, ``search_docs(query)``. Every
answer is a pure function of the arguments (:func:`answer`), and so is the time
it takes (:func:`delay_s`), so runs of the same session wait equally long.
No network is used.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import math
import random

__all__ = ["answer", "delay_s", "found", "main"]

WORDS = ("cache", "login", "parser", "timeout", "upload", "search", "export", "retry")


def _seed(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")


def found(query: str, n: int = 6) -> list[int]:
    """The issue numbers ``search_docs(query)`` returns."""
    return random.Random(_seed(f"search:{query}")).sample(range(1000, 9999), n)


def answer(tool: str, value: str) -> str:
    if tool == "search_docs":
        return "Matching issues:\n" + "\n".join(f"- issue {n}" for n in found(value))
    rng = random.Random(_seed(f"{tool}:{value}"))
    body = " ".join(rng.choice(WORDS) for _ in range(80))
    return f"{tool} {value}\n{body}\n"


def delay_s(spec: str, tool: str, value: str) -> float:
    """``fixed:<s>``, or ``lognormal:<median s>:<sigma>`` drawn from the arguments."""
    kind, *rest = spec.split(":")
    if kind == "fixed":
        return float(rest[0])
    if kind == "lognormal":
        z = random.Random(_seed(f"delay:{tool}:{value}")).gauss(0.0, 1.0)
        return float(rest[0]) * math.exp(float(rest[1]) * z)
    raise ValueError(f"unknown delay {spec!r}")


def main() -> None:
    from mcp.server.mcpserver import MCPServer

    ap = argparse.ArgumentParser()
    ap.add_argument("--delay", default="fixed:1")
    spec = ap.parse_args().delay
    app = MCPServer("remote-bench")

    async def reply(tool: str, value: str) -> str:
        await asyncio.sleep(delay_s(spec, tool, value))
        return answer(tool, value)

    @app.tool()
    async def get_issue(number: int) -> str:
        """Read one issue."""
        return await reply("get_issue", str(number))

    @app.tool()
    async def read_doc(path: str) -> str:
        """Read one page."""
        return await reply("read_doc", path)

    @app.tool()
    async def search_docs(query: str) -> str:
        """Search the issues."""
        return await reply("search_docs", query)

    app.run()


if __name__ == "__main__":
    main()
