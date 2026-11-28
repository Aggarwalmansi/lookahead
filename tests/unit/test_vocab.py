"""Every vocabulary mapping has a test (PRD Section 4)."""

from __future__ import annotations

import pytest

from lookahead.ltf.schema import CanonicalTool as T
from lookahead.ltf.schema import Effect
from lookahead.ltf.vocab import (
    CLAUDE_CODE_EFFECTS,
    CLAUDE_CODE_TOOLS,
    classify_mcp,
    classify_shell,
    map_claude_code,
)

EXPECTED_CLAUDE_CODE = {
    "Read": T.READ_FILE,
    "NotebookRead": T.READ_FILE,
    "Write": T.WRITE_FILE,
    "Edit": T.EDIT_FILE,
    "MultiEdit": T.EDIT_FILE,
    "NotebookEdit": T.EDIT_FILE,
    "Glob": T.SEARCH_FILES,
    "Grep": T.SEARCH_TEXT,
    "LS": T.LIST_DIR,
    "WebFetch": T.WEB_FETCH,
    "WebSearch": T.WEB_SEARCH,
    "TodoWrite": T.TODO,
    "TodoRead": T.TODO,
    "Task": T.SUBAGENT,
    "Agent": T.SUBAGENT,
    "BashOutput": T.OTHER,
    "KillShell": T.OTHER,
    "KillBash": T.OTHER,
    "ExitPlanMode": T.OTHER,
    "EnterPlanMode": T.OTHER,
    "AskUserQuestion": T.OTHER,
    "Skill": T.OTHER,
    "SlashCommand": T.OTHER,
    "ToolSearch": T.OTHER,
}


def test_claude_code_table_fully_tested() -> None:
    assert EXPECTED_CLAUDE_CODE == CLAUDE_CODE_TOOLS


@pytest.mark.parametrize(("raw", "tool"), sorted(EXPECTED_CLAUDE_CODE.items()))
def test_map_claude_code_builtin(raw: str, tool: T) -> None:
    m = map_claude_code(raw, {})
    assert m.tool == tool
    assert m.server == "builtin"
    assert m.effect == CLAUDE_CODE_EFFECTS.get(raw, Effect.UNKNOWN)


def test_effect_defaults_are_conservative() -> None:
    # Only pure local reads are E0; nothing is E1/E2 before day 8.
    assert {e for e in CLAUDE_CODE_EFFECTS.values()} <= {
        Effect.LOCAL_READ,
        Effect.LOCAL_WRITE,
        Effect.NET_READ_UNTRUSTED,
    }
    assert map_claude_code("SomethingNew", {}).tool == T.OTHER
    assert map_claude_code("SomethingNew", {}).effect == Effect.UNKNOWN
    assert map_claude_code("Bash", {"command": "ls"}).effect == Effect.UNKNOWN
    assert map_claude_code("mcp__fs__read_file", {}).effect == Effect.UNKNOWN


def test_map_claude_code_bash_and_mcp() -> None:
    m = map_claude_code("Bash", {"command": "uv run pytest tests/unit -q"})
    assert m.tool == T.RUN_TESTS
    assert m.targets == ("tests/unit",)
    assert map_claude_code("Bash", {}).tool == T.RUN_SHELL_WRITE
    m = map_claude_code("mcp__github__get_issue", {})
    assert (m.server, m.tool) == ("github", T.MCP_READ)


@pytest.mark.parametrize(
    ("raw", "server", "tool"),
    [
        ("mcp__github__get_issue", "github", T.MCP_READ),
        ("mcp__github__list_pull_requests", "github", T.MCP_READ),
        ("mcp__github__create_issue", "github", T.MCP_WRITE),
        ("mcp__github__add_comment", "github", T.MCP_WRITE),
        ("mcp__my_server__search_docs", "my_server", T.MCP_READ),
        ("mcp__fs__read-file", "fs", T.MCP_READ),
        ("mcp__noseparator", "unknown", T.MCP_WRITE),
    ],
)
def test_classify_mcp(raw: str, server: str, tool: T) -> None:
    assert classify_mcp(raw) == (server, tool)


@pytest.mark.parametrize(
    ("cmd", "tool", "targets"),
    [
        # tests
        ("pytest", T.RUN_TESTS, ()),
        ("pytest tests/test_a.py::test_x -q", T.RUN_TESTS, ("tests/test_a.py::test_x",)),
        ("pytest -k 'slow and not db' tests", T.RUN_TESTS, ("tests",)),
        ("python -m pytest tests/", T.RUN_TESTS, ("tests/",)),
        ("python3 -m unittest discover", T.RUN_TESTS, ("discover",)),
        ("uv run pytest -x", T.RUN_TESTS, ()),
        ("poetry run pytest a", T.RUN_TESTS, ("a",)),
        ("PYTHONPATH=src pytest", T.RUN_TESTS, ()),
        ("cd pkg && pytest 2>&1 | tail -20", T.RUN_TESTS, ()),
        ("timeout 60 pytest t", T.RUN_TESTS, ("t",)),
        ("npm test", T.RUN_TESTS, ()),
        ("npm run test -- --watch=false", T.RUN_TESTS, ()),
        ("yarn test:unit", T.RUN_TESTS, ()),
        ("pnpm test", T.RUN_TESTS, ()),
        ("npx jest src", T.RUN_TESTS, ("src",)),
        ("go test ./...", T.RUN_TESTS, ("./...",)),
        ("cargo test my_test", T.RUN_TESTS, ("my_test",)),
        ("tox -e py311", T.RUN_TESTS, ("py311",)),
        ("make test", T.RUN_TESTS, ("test",)),
        ("make check", T.RUN_TESTS, ("check",)),
        # builds
        ("make", T.RUN_BUILD, ()),
        ("make all", T.RUN_BUILD, ("all",)),
        ("cargo build --release", T.RUN_BUILD, ()),
        ("go build ./cmd/x", T.RUN_BUILD, ()),
        ("npm run build", T.RUN_BUILD, ()),
        ("python -m build", T.RUN_BUILD, ()),
        ("uv build", T.RUN_BUILD, ()),
        ("mvn package", T.RUN_BUILD, ()),
        # lint
        ("ruff check src", T.RUN_LINT, ()),
        ("ruff format --check .", T.RUN_LINT, ()),
        ("mypy src", T.RUN_LINT, ()),
        ("npx eslint .", T.RUN_LINT, ()),
        ("cargo clippy", T.RUN_LINT, ()),
        ("black --check .", T.RUN_LINT, ()),
        ("npm run lint", T.RUN_LINT, ()),
        ("tsc --noEmit", T.RUN_LINT, ()),
        # lint forms that rewrite files
        ("ruff format .", T.RUN_SHELL_WRITE, ()),
        ("ruff check --fix .", T.RUN_SHELL_WRITE, ()),
        ("black .", T.RUN_SHELL_WRITE, ()),
        # git
        ("git status", T.GIT_READ, ()),
        ("git diff HEAD~1", T.GIT_READ, ()),
        ("git log --oneline -5", T.GIT_READ, ()),
        ("git -C sub show HEAD", T.GIT_READ, ()),
        ("git --no-pager diff", T.GIT_READ, ()),
        ("git branch", T.GIT_READ, ()),
        ("git branch --list", T.GIT_READ, ()),
        ("git branch new-feature", T.GIT_WRITE, ()),
        ("git log --output=x.txt", T.GIT_WRITE, ()),
        ("git commit -m x", T.GIT_WRITE, ()),
        ("git add . && git commit -m x", T.GIT_WRITE, ()),
        ("git push", T.GIT_WRITE, ()),
        ("cd x && git status", T.GIT_READ, ()),
        # plain reads
        ("ls -la", T.RUN_SHELL_READ, ()),
        ("cat a.py | grep foo", T.RUN_SHELL_READ, ()),
        ("find . -name '*.py'", T.RUN_SHELL_READ, ()),
        ("rg TODO src 2>/dev/null", T.RUN_SHELL_READ, ()),
        ("git status && ls", T.RUN_SHELL_READ, ()),
        # writes / unknown
        ("find . -name x -delete", T.RUN_SHELL_WRITE, ()),
        ("find . -exec rm {} ;", T.RUN_SHELL_WRITE, ()),
        ("cat a > b", T.RUN_SHELL_WRITE, ()),
        ("ls >> log", T.RUN_SHELL_WRITE, ()),
        ("cat $(echo a)", T.RUN_SHELL_WRITE, ()),
        ("cat `echo a`", T.RUN_SHELL_WRITE, ()),
        ("python script.py", T.RUN_SHELL_WRITE, ()),
        ("rm -rf build", T.RUN_SHELL_WRITE, ()),
        ("pip install x", T.RUN_SHELL_WRITE, ()),
        ("echo 'unterminated", T.RUN_SHELL_WRITE, ()),
        ("", T.RUN_SHELL_WRITE, ()),
        ("cd x", T.RUN_SHELL_WRITE, ()),
    ],
)
def test_classify_shell(cmd: str, tool: T, targets: tuple[str, ...]) -> None:
    sc = classify_shell(cmd)
    assert sc.tool == tool
    assert sc.targets == targets
