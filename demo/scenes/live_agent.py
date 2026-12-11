"""Scripted agent for the demo's live ``lookahead top`` scene.

It drives the real gateway (``lookahead gateway run``) over stdio MCP, the
same way Claude Code would, and works through a small bug fix in a throwaway
repository:

- read the code;
- run the tests;
- edit the file;
- rerun the tests;
- inspect the diff.

It pauses between calls, as a model does while it thinks. That pause is
when Lookahead may speculate the next call.

Everything lives under ``--work``:
- the repository, the gateway's ``LOOKAHEAD_HOME`` and its session trace;
- nothing comes from ``~/.claude`` or ``~/.lookahead``.

Usage::

    python demo/scenes/live_agent.py --work demo/build/live [--bundle DIR] [--think 2.5]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

APP = '''"""Tiny money helpers."""


def add_cents(a: int, b: int) -> int:
    return a - b  # bug: should add


def fmt(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02d}"
'''

FIXED = APP.replace("return a - b  # bug: should add", "return a + b")

TESTS = """from money import add_cents, fmt


def test_add() -> None:
    assert add_cents(150, 275) == 425


def test_fmt() -> None:
    assert fmt(425) == "$4.25"
"""


def make_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    (repo / "money.py").write_text(APP)
    (repo / "test_money.py").write_text(TESTS)
    (repo / "README.md").write_text("# money\n\nTiny money helpers. Run `pytest -q`.\n")
    env = {
        "PATH": "/usr/bin:/bin",
        "GIT_AUTHOR_NAME": "demo",
        "GIT_AUTHOR_EMAIL": "demo@example.invalid",
        "GIT_COMMITTER_NAME": "demo",
        "GIT_COMMITTER_EMAIL": "demo@example.invalid",
    }
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"], ["git", "commit", "-q", "-m", "init"]):
        subprocess.run(cmd, cwd=repo, env=env, check=True, capture_output=True)


# (tool, arguments) in order; "EDIT" is the agent's own file edit (not an MCP call).
SCRIPT: list[tuple[str, dict[str, str]]] = [
    ("list_dir", {"path": "."}),
    ("read_file", {"path": "README.md"}),
    ("read_file", {"path": "money.py"}),
    ("read_file", {"path": "test_money.py"}),
    ("run_tests", {}),
    ("search_text", {"pattern": "add_cents"}),
    ("read_file", {"path": "money.py"}),
    ("EDIT", {}),
    ("git_diff", {}),
    ("run_tests", {}),
    ("git_status", {}),
    ("read_file", {"path": "money.py"}),
    ("run_tests", {}),
    ("git_diff", {}),
]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--bundle", type=Path)
    ap.add_argument("--think", type=float, default=2.5)
    ap.add_argument("--start-delay", type=float, default=0.0)
    args = ap.parse_args()
    work = args.work.resolve()
    home, repo = work / "home", work / "repo"
    if work.exists():
        subprocess.run(["rm", "-rf", str(work)], check=True)
    home.mkdir(parents=True)
    (home / "config.toml").write_text('mode = "on"\n')
    make_repo(repo)
    gw = [
        "-m", "lookahead.ui.cli", "gateway", "run", "--project", str(repo),
        "--test-command", f"{sys.executable} -m pytest -q -p no:cacheprovider",
    ]  # fmt: skip
    if args.bundle is not None:
        gw += ["--bundle", str(args.bundle.resolve())]
    env = {**os.environ, "LOOKAHEAD_HOME": str(home)}
    params = StdioServerParameters(command=sys.executable, args=gw, env=env, cwd=str(repo))
    time.sleep(args.start_delay)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        for tool, a in SCRIPT:
            if tool == "EDIT":
                (repo / "money.py").write_text(FIXED)
            else:
                await s.call_tool(tool, a)
            await asyncio.sleep(args.think)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
