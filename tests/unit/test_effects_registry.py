"""Every registry entry is tested (day-8 acceptance, PRD 7.2 item 1).

EXPECTED is written independently of registry.yaml: the test fails if the
registry gains, loses or reclassifies an entry without this table changing.
"""

from __future__ import annotations

from typing import Any

import pytest

from lookahead.effects.classify import Classifier, ServerRef, split_mcp_name
from lookahead.effects.config import EffectsConfig
from lookahead.effects.registry import load_registry, parse_registry
from lookahead.ltf.schema import Effect

E0, E1, E2, E3, E4, E5, U = (
    Effect.LOCAL_READ,
    Effect.HERMETIC_COMPUTE,
    Effect.NET_READ_TRUSTED,
    Effect.NET_READ_UNTRUSTED,
    Effect.LOCAL_WRITE,
    Effect.EXTERNAL_EFFECT,
    Effect.UNKNOWN,
)
SHELL = "shell"

EXPECTED: dict[str, Effect | str] = {
    # Claude Code
    "claude-code:Read": E0,
    "claude-code:Glob": E0,
    "claude-code:Grep": E0,
    "claude-code:Edit": E4,
    "claude-code:Write": E4,
    "claude-code:NotebookEdit": E4,
    "claude-code:WebFetch": E3,
    "claude-code:WebSearch": E3,
    "claude-code:Bash": SHELL,
    "claude-code:PowerShell": U,
    "claude-code:Monitor": U,
    "claude-code:Agent": U,
    "claude-code:TodoWrite": E4,
    "claude-code-legacy:LS": E0,
    "claude-code-legacy:NotebookRead": E0,
    "claude-code-legacy:MultiEdit": E4,
    "claude-code-legacy:Task": U,
    # Codex
    "codex:exec_command": SHELL,
    "codex:write_stdin": U,
    # Cline
    "cline:read_files": E0,
    "cline:search_codebase": E0,
    "cline:apply_patch": E4,
    "cline:editor": E4,
    "cline:fetch_web_content": E3,
    "cline:run_commands": U,
    # Lookahead's own built-in tool server (PRD 10.3)
    **{
        f"lookahead:{t}": E0
        for t in ("read_file", "list_dir", "search_text", "git_status", "git_diff", "git_log")
    },
    "lookahead:run_tests": E1,
    "lookahead:run_command": E0,  # no command; with one, the shell verdict (below)
    # MCP filesystem
    **{
        f"filesystem:{t}": E0
        for t in (
            "read_text_file",
            "read_file",
            "read_media_file",
            "read_multiple_files",
            "list_directory",
            "list_directory_with_sizes",
            "directory_tree",
            "search_files",
            "get_file_info",
            "list_allowed_directories",
        )
    },
    **{
        f"filesystem:{t}": E4
        for t in (
            "create_directory",
            "write_file",
            "append_file",
            "edit_file",
            "move_file",
            "copy_file",
        )
    },
    # MCP git
    **{
        f"git:{t}": E0
        for t in (
            "git_status",
            "git_diff_unstaged",
            "git_diff_staged",
            "git_diff",
            "git_log",
            "git_show",
            "git_branch",
            "git_remote",
        )
    },
    **{
        f"git:{t}": E4
        for t in (
            "git_commit",
            "git_add",
            "git_reset",
            "git_create_branch",
            "git_checkout",
            "git_merge",
        )
    },
    # MCP fetch
    "fetch:fetch": E3,
    # GitHub MCP
    **{
        f"github:{t}": E2
        for t in (
            "get_me",
            "issue_read",
            "list_issues",
            "search_issues",
            "get_label",
            "list_issue_types",
        )
    },
    **{
        f"github:{t}": E5
        for t in (
            "issue_write",
            "add_issue_comment",
            "sub_issue_write",
            "create_pull_request",
            "merge_pull_request",
            "create_or_update_file",
            "push_files",
            "delete_file",
            "create_branch",
            "fork_repository",
            "create_repository",
        )
    },
}

#: (read-only command, write command) used for each shell-backed entry.
SHELL_PROBES = ("git status --porcelain", "pytest -q", "rm -rf build")

REG = load_registry()
PACKAGE = {k: s.packages[0] for k, s in REG.servers.items()}


def test_registry_matches_expected_table() -> None:
    got = {e.key: (SHELL if e.shell else e.effect) for e in REG.entries()}
    assert got == EXPECTED


@pytest.mark.parametrize("entry", REG.entries(), ids=lambda e: e.key)
def test_entry_has_source(entry: Any) -> None:
    assert entry.source.startswith(("https://", "tests/fixtures/", "PRD.md")), entry.key


def _classify(c: Classifier, key: str, args: object) -> Effect:
    group, tool = key.split(":", 1)
    if group in REG.servers:
        return c.mcp(ServerRef("my-" + group, PACKAGE[group]), tool, args).effect
    agent = group.removesuffix("-legacy")
    return c.builtin(agent, tool, args).effect


@pytest.mark.parametrize("key", sorted(EXPECTED), ids=str)
def test_entry_classifies_as_expected(key: str) -> None:
    c = Classifier()
    want = EXPECTED[key]
    if want == SHELL:
        entry = next(e for e in REG.entries() if e.key == key)
        arg = entry.shell or ""
        assert _classify(c, key, {arg: SHELL_PROBES[0]}) is E0
        assert _classify(c, key, {arg: SHELL_PROBES[1]}) is E1
        assert _classify(c, key, {arg: SHELL_PROBES[2]}) is U
        assert _classify(c, key, {}) is U
    else:
        assert _classify(c, key, {}) is want


def test_shell_tool_guards() -> None:
    c = Classifier()
    assert (
        c.builtin("claude-code", "Bash", {"command": "ls", "run_in_background": True}).effect is U
    )
    assert c.builtin("codex", "exec_command", {"cmd": "ls", "tty": True}).effect is U
    assert c.builtin("codex", "exec_command", {"cmd": "ls", "shell": "fish"}).effect is U
    assert c.builtin("codex", "exec_command", {"cmd": "ls", "shell": "bash"}).effect is E0


def test_unregistered_tools_are_unknown() -> None:
    c = Classifier()
    assert c.builtin("claude-code", "SomeNewTool").effect is U
    assert c.builtin("cursor", "read_file").effect is U  # Cursor has no documented API names
    assert c.builtin("unknown-agent", "Read").effect is U
    assert c.mcp(ServerRef("x", PACKAGE["filesystem"]), "brand_new_tool").effect is U


def test_mcp_matches_by_package_not_by_name() -> None:
    c = Classifier()
    # A server merely *named* filesystem is not the reference server.
    assert c.mcp(ServerRef("filesystem"), "read_text_file").effect is U
    assert c.mcp(ServerRef("filesystem", "evil-pkg"), "read_text_file").effect is U
    assert c.claude_code("mcp__filesystem__read_text_file").effect is U
    # The user can say which package their server is.
    cfg = EffectsConfig(servers={"fs": PACKAGE["filesystem"]})
    assert Classifier(cfg).claude_code("mcp__fs__read_text_file").effect is E0


def test_e2_carries_package_hosts() -> None:
    c = Classifier()
    r = c.mcp(ServerRef("gh", "github-mcp-server"), "issue_read")
    assert r.effect is E2
    assert r.hosts == ("api.github.com",)
    r = c.mcp(ServerRef("gh", "https://api.githubcopilot.com/mcp/"), "issue_read")
    assert r.hosts == ("api.githubcopilot.com",)
    assert c.mcp(ServerRef("gh", "github-mcp-server"), "issue_write").hosts == ()


def test_overrides_are_final_and_can_loosen() -> None:
    cfg = EffectsConfig(
        overrides={"mcp:mine:get_thing": E0, "claude-code:Read": E4, "mcp:other:*": E3}
    )
    c = Classifier(cfg)
    r = c.mcp(ServerRef("mine"), "get_thing")
    assert (r.effect, r.source) == (E0, "override")
    assert c.builtin("claude-code", "Read").effect is E4
    assert c.mcp(ServerRef("other"), "anything").effect is E3


def test_split_mcp_name() -> None:
    assert split_mcp_name("mcp__github__issue_read") == ("github", "issue_read")
    assert split_mcp_name("mcp__a__b__c") == ("a", "b__c")
    assert split_mcp_name("mcp__nope") is None
    assert split_mcp_name("Read") is None


def test_parse_registry_rejects_bad_entries() -> None:
    base: dict[str, Any] = {"version": 1, "agents": {}, "mcp_servers": {}}
    with pytest.raises(ValueError, match="exactly one"):
        parse_registry(
            {
                **base,
                "agents": {"a": {"source": "s", "tools": {"t": {"effect": "E0", "shell": "c"}}}},
            }
        )
    with pytest.raises(ValueError, match="package"):
        parse_registry({**base, "mcp_servers": {"s": {"source": "s", "tools": {}}}})
    dup = {"source": "s", "packages": ["p"], "tools": {}}
    with pytest.raises(ValueError, match="claimed"):
        parse_registry({**base, "mcp_servers": {"a": dup, "b": dup}})


def test_run_tests_command_must_be_a_test_runner() -> None:
    """Found in the day-10 real session: the agent passed ruff, mypy and env commands."""
    c = Classifier()
    lk = ServerRef("lookahead", "lookahead-agent")
    assert c.mcp(lk, "run_tests", {}).effect is E1
    assert c.mcp(lk, "run_tests", {"command": "pytest -q tests/unit"}).effect is E1
    for cmd in (
        "ruff check src",
        "mypy src",
        "/usr/bin/env X=1 pytest",
        "rm -rf /",
        "make test install",
    ):
        assert c.mcp(lk, "run_tests", {"command": cmd}).effect is U, cmd
    assert c.mcp(lk, "run_tests", {"command": ["pytest"]}).effect is U


def test_run_command_takes_the_shell_verdict() -> None:
    """Day 12: the reference agent's bash tool is exactly as safe as its command."""
    c = Classifier()
    lk = ServerRef("lookahead", "lookahead-agent")
    assert c.mcp(lk, "run_command", {"command": "cat a.py"}).effect is E0
    assert c.mcp(lk, "run_command", {"command": "grep -rn foo src"}).effect is E0
    assert c.mcp(lk, "run_command", {"command": "python -m pytest -q"}).effect is E1
    for cmd in ("sed -i s/a/b/ f.py", "python x.py", "rm -rf /", "cd src && ls"):
        assert c.mcp(lk, "run_command", {"command": cmd}).effect is U, cmd
