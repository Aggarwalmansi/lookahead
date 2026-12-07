"""Gateway conformance and integration tests (PRD 10, 16.1 "Integration").

An MCP client from the official SDK talks to the real gateway process over
stdio. The gateway proxies a fake upstream that is itself a FastMCP server
from the SDK. Checks:
- the protocol: initialize, tools/list, tools/call, list_changed;
- aggregation and name-spacing, with annotations passed through;
- upstream errors returned verbatim;
- crash recovery;
- env passthrough with ``${VAR}``;
- built-in tools;
- the LTF session trace;
- fail-open.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from lookahead.gateway.config import save_all
from lookahead.ltf.io import read_sessions

FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "mcp" / "fake_server.py"
pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("print('hi')\n")
    monkeypatch.setenv("LOOKAHEAD_HOME", str(home))
    if shutil.which("git"):
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    save_all(
        {
            str(repo.resolve()): {
                "fake": {
                    "command": sys.executable,
                    "args": [str(FAKE)],
                    "env": {"FAKE_TOKEN": "${LOOKAHEAD_TEST_SECRET:-fallback}"},
                }
            }
        },
        home / "upstreams.toml",
    )
    (home / "config.toml").write_text('mode = "on"\n')
    return home, repo


@asynccontextmanager
async def gateway(
    home: Path, repo: Path, extra_env: dict[str, str] | None = None, notes: list[Any] | None = None
) -> AsyncIterator[ClientSession]:
    env = {**os.environ, "LOOKAHEAD_HOME": str(home), **(extra_env or {})}
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "lookahead.ui.cli",
            "gateway",
            "run",
            "--project",
            str(repo),
            "--test-command",
            "true",
        ],
        env=env,
    )

    async def on_message(message: Any) -> None:
        if notes is not None:
            notes.append(message)

    async with stdio_client(params) as (r, w), ClientSession(r, w, message_handler=on_message) as s:
        await s.initialize()
        yield s


def text(r: types.CallToolResult) -> str:
    return "".join(b.text for b in r.content if isinstance(b, types.TextContent))


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_conformance_and_proxying(world: tuple[Path, Path]) -> None:
    home, repo = world

    async def main() -> None:
        notes: list[Any] = []
        async with gateway(home, repo, {"LOOKAHEAD_TEST_SECRET": "s3cret"}, notes) as s:
            tools = {t.name: t for t in (await s.list_tools()).tools}
            for b in (
                "read_file",
                "list_dir",
                "search_text",
                "git_status",
                "git_diff",
                "git_log",
                "run_tests",
            ):
                assert b in tools
            assert "fake__echo" in tools
            assert tools["fake__echo"].annotations is not None
            assert tools["fake__echo"].annotations.readOnlyHint is True
            assert tools["fake__echo"].inputSchema["required"] == ["text"]
            # Proxying, verbatim errors, unknown tools.
            assert text(await s.call_tool("fake__echo", {"text": "hello"})) == "hello"
            r = await s.call_tool("fake__fail", {"message": "boom"})
            assert r.isError
            assert "boom" in text(r)
            r = await s.call_tool("nope", {})
            assert r.isError
            assert "unknown tool" in text(r)
            # Env passthrough with ${VAR} expansion; the secret reaches the upstream only.
            assert text(await s.call_tool("fake__env", {"name": "FAKE_TOKEN"})) == "s3cret"
            # Non-idempotent calls are never repeated.
            assert text(await s.call_tool("fake__bump", {})) == "1"
            assert text(await s.call_tool("fake__bump", {})) == "2"
            # A crashed upstream is restarted; the crashing call is an error, not a hang.
            r = await s.call_tool("fake__crash", {})
            assert r.isError
            assert text(await s.call_tool("fake__echo", {"text": "back"})) == "back"
            # tools/list_changed is forwarded.
            await s.call_tool("fake__add_tool", {"name": "late"})
            for _ in range(50):
                if any(
                    isinstance(n, types.ServerNotification)
                    and isinstance(n.root, types.ToolListChangedNotification)
                    for n in notes
                ):
                    break
                await asyncio.sleep(0.05)
            names = {t.name for t in (await s.list_tools()).tools}
            assert "fake__late" in names
            assert text(await s.call_tool("fake__late", {})) == "I am late"
            # Built-in tools.
            r = await s.call_tool("read_file", {"path": "a.py"})
            assert text(r) == "print('hi')\n"
            assert text(await s.call_tool("list_dir", {"path": "."})).splitlines()[-1] == "a.py"
            assert (await s.call_tool("read_file", {"path": "/etc/passwd"})).isError
            r = await s.call_tool("read_file", {"path": "a.py"})  # served from the cache
            assert text(r) == "print('hi')\n"
            assert not (await s.call_tool("run_tests", {})).isError

    run(main())
    # The session trace: valid LTF, no contents, one step per call.
    sessions = home / "sessions"
    sid = (sessions / "latest").read_text().strip()
    (sess,) = read_sessions(sessions / f"{sid}.ltf.jsonl")
    assert sess.source.value == "lookahead_gateway"
    raw = (sessions / f"{sid}.ltf.jsonl").read_text()
    assert "s3cret" not in raw
    assert "print('hi')" not in raw
    tools_called = [tc.tool_raw for st in sess.steps for tc in st.tool_calls]
    assert tools_called[0] == "mcp__fake__echo"
    outcomes = [tc.spec.outcome.value for st in sess.steps for tc in st.tool_calls if tc.spec]
    assert "hit" in outcomes  # the second read of a.py came from the verified cache
    metrics = json.loads((sessions / f"{sid}.metrics.json").read_text())
    assert metrics["upstreams"]["fake"]["restarts"] >= 1
    assert metrics["metrics"]["cache_hits"] >= 1


def test_cli_top_once(world: tuple[Path, Path]) -> None:
    home, repo = world

    async def main() -> None:
        async with gateway(home, repo) as s:
            await s.call_tool("fake__echo", {"text": "x"})

    run(main())
    r = subprocess.run(
        [sys.executable, "-m", "lookahead.ui.cli", "top", "--once"],
        env={**os.environ, "LOOKAHEAD_HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    assert "lookahead top" in r.stdout
    assert "mcp__fake__echo" in r.stdout


def test_in_process_gateway_with_memory_streams(world: tuple[Path, Path]) -> None:
    """The same gateway, served over in-memory streams (also gives coverage)."""
    import anyio
    from mcp.shared.memory import create_client_server_memory_streams

    from lookahead.engine.types import Proposal, ToolCall, ToolResult
    from lookahead.gateway.server import Gateway, GatewayOptions

    _home, repo = world
    listing = ToolCall("lookahead", "list_dir", {"path": "."}, "lookahead-agent")

    class Src:
        def observe(self, call: ToolCall, result: ToolResult) -> None:
            pass

        def propose(self) -> list[Proposal]:
            return [Proposal(listing, 0.9)]

    async def main() -> dict[str, Any]:
        gw = Gateway(GatewayOptions(project=repo, test_command="true", source=Src()))
        async with (
            create_client_server_memory_streams() as (client, server),
            anyio.create_task_group() as tg,
        ):
            tg.start_soon(gw.serve, server[0], server[1])
            async with ClientSession(client[0], client[1]) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                assert "fake__echo" in names
                assert gw.engine is not None
                gw.engine.lead.observe(5.0)
                assert text(await s.call_tool("fake__echo", {"text": "m"})) == "m"
                assert text(await s.call_tool("read_file", {"path": "a.py"})) == "print('hi')\n"
                assert gw.runner is not None
                await gw.runner.idle()  # the proposed list_dir runs
                r = await s.call_tool("list_dir", {"path": "."})
                assert "a.py" in text(r)
                st = gw.status()
                tg.cancel_scope.cancel()
        return st

    st = anyio.run(main)
    assert st["upstreams"]["fake"]["tools"] >= 7
    assert st["fail_open"] == 0
    assert "miss" in st["handler_ms"]


def test_sigterm_shutdown_is_clean(world: tuple[Path, Path]) -> None:
    """Found in the day-10 real session: killed gateways left empty traces and sandboxes."""
    import signal
    import time

    home, repo = world
    sb_root = home / "sandboxes"
    sb_root.mkdir(parents=True, exist_ok=True)
    (sb_root / "999999").mkdir()  # left by a gateway that no longer exists
    proc = subprocess.Popen(
        [sys.executable, "-m", "lookahead.ui.cli", "gateway", "run", "--project", str(repo)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={**os.environ, "LOOKAHEAD_HOME": str(home)},
    )  # fmt: skip
    try:
        latest = home / "sessions" / "latest"
        deadline = time.monotonic() + 60
        while not (latest.exists() and (sb_root / str(proc.pid)).exists()):
            assert time.monotonic() < deadline, "gateway did not start"
            assert proc.poll() is None, "gateway exited early"
            time.sleep(0.05)
        sid = latest.read_text().strip()
        trace = home / "sessions" / f"{sid}.ltf.jsonl"
        assert trace.read_text().count('"record":"session"') == 1  # header flushed at once
        assert not (sb_root / "999999").exists()  # stale sandbox removed
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    records = [json.loads(line) for line in trace.read_text().splitlines()]
    assert records[-1]["record"] == "session"
    assert records[-1]["ended_at"] is not None
    assert not (sb_root / str(proc.pid)).exists() or not any((sb_root / str(proc.pid)).iterdir())
