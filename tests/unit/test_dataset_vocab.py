"""Every dataset vocabulary entry is tested (PRD Section 4), plus content
digesting in canonical args (ADR 0002)."""

from __future__ import annotations

import json

import pytest

from lookahead.ltf.canonical import CONTENT_FIELDS, args_key, canonical_json, content_digest
from lookahead.ltf.schema import CanonicalTool as T
from lookahead.ltf.schema import Effect
from lookahead.ltf.vocab import (
    EDITOR_COMMANDS,
    SCAFFOLD_TOOLS,
    SWE_AGENT_COMMANDS,
    is_known_scaffold_tool,
    map_claude_code,
    map_scaffold_tool,
    map_swe_agent_command,
)


@pytest.mark.parametrize(("cmd", "want"), sorted(SWE_AGENT_COMMANDS.items()))
def test_swe_agent_command_table(cmd: str, want: tuple[T, Effect]) -> None:
    m = map_swe_agent_command(cmd, {"command": cmd})
    assert (m.tool, m.effect) == want


def test_swe_agent_bash_and_unknown() -> None:
    assert map_swe_agent_command("bash", {"command": "pytest -q"}).tool == T.RUN_TESTS
    assert map_swe_agent_command("bash", {"command": "ls"}).tool == T.RUN_SHELL_READ
    assert map_swe_agent_command("bash", {"command": "ls"}).effect == Effect.UNKNOWN
    m = map_swe_agent_command("exit_cost", {})
    assert (m.tool, m.effect) == (T.OTHER, Effect.UNKNOWN)


@pytest.mark.parametrize(("sub", "want"), sorted(EDITOR_COMMANDS.items()))
@pytest.mark.parametrize("scaffold", ["sweagent", "openhands"])
def test_editor_commands(scaffold: str, sub: str, want: tuple[T, Effect]) -> None:
    m = map_scaffold_tool(scaffold, "str_replace_editor", {"command": sub, "path": "a.py"})
    assert (m.tool, m.effect) == want


def test_editor_unknown_subcommand() -> None:
    m = map_scaffold_tool("sweagent", "str_replace_editor", {"command": "explode"})
    assert (m.tool, m.effect) == (T.OTHER, Effect.UNKNOWN)


_ENTRIES = [
    (scaffold, name, entry)
    for scaffold, table in sorted(SCAFFOLD_TOOLS.items())
    for name, entry in sorted(table.items())
]


@pytest.mark.parametrize(("scaffold", "name", "entry"), _ENTRIES)
def test_every_scaffold_entry(scaffold: str, name: str, entry: object) -> None:
    assert is_known_scaffold_tool(scaffold, name)
    if entry is None:
        m = map_scaffold_tool(scaffold, name, {"command": "pytest tests/"})
        assert m.tool == T.RUN_TESTS
        assert m.effect == Effect.UNKNOWN
        assert map_scaffold_tool(scaffold, name, {"command": "git status"}).tool == T.GIT_READ
    elif entry == "editor":
        assert map_scaffold_tool(scaffold, name, {"command": "view"}).tool == T.READ_FILE
    else:
        m = map_scaffold_tool(scaffold, name, {})
        assert (m.tool, m.effect) == entry


def test_scaffold_unknowns_are_conservative() -> None:
    for scaffold in [*SCAFFOLD_TOOLS, "never-heard-of-it"]:
        m = map_scaffold_tool(scaffold, "frobnicate", {})
        assert (m.tool, m.effect) == (T.OTHER, Effect.UNKNOWN)
        assert not is_known_scaffold_tool(scaffold, "frobnicate")


def test_claudecode_scaffold_uses_claude_code_table() -> None:
    for name, args in [("Read", {"file_path": "a"}), ("Bash", {"command": "ls"}), ("Grep", {})]:
        assert map_scaffold_tool("claudecode", name, args) == map_claude_code(name, args)
    assert is_known_scaffold_tool("claudecode", "mcp__gh__get_issue")
    assert is_known_scaffold_tool("claudecode", "Bash")
    assert not is_known_scaffold_tool("claudecode", "frobnicate")


def test_no_write_tool_is_labelled_read() -> None:
    """Writes never get a read effect (conservative labels)."""
    for tool, effect in [*SWE_AGENT_COMMANDS.values(), *EDITOR_COMMANDS.values()]:
        if tool in {T.EDIT_FILE, T.WRITE_FILE}:
            assert effect == Effect.LOCAL_WRITE


# -- content digests ---------------------------------------------------------


@pytest.mark.parametrize("field", sorted(CONTENT_FIELDS))
def test_content_fields_are_digested(field: str) -> None:
    c = canonical_json({field: "SECRET body\n", "path": "a.py"})
    assert isinstance(c, dict)
    assert c[field] == content_digest("SECRET body\n")
    assert "SECRET" not in json.dumps(c)


def test_content_digest_preserves_equality_classes() -> None:
    a = canonical_json({"file_path": "a", "old_string": "x", "new_string": "y"})
    b = canonical_json({"file_path": "a", "old_string": "x", "new_string": "y"})
    c = canonical_json({"file_path": "a", "old_string": "x", "new_string": "z"})
    assert args_key("edit_file", a) == args_key("edit_file", b) != args_key("edit_file", c)


def test_nested_content_digested() -> None:
    c = canonical_json({"edits": [{"old_string": "SECRET1", "new_string": "SECRET2"}]})
    assert "SECRET" not in json.dumps(c)


def test_new_path_fields() -> None:
    c = canonical_json({"filePath": "/testbed/x/../a.py", "workdir": "/testbed"}, "/testbed")
    assert c == {"filePath": "a.py", "workdir": "."}
