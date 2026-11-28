"""Mapping from source tool names to the canonical vocabulary (PRD Section 4).

One mapping table per source: Claude Code built-ins (day 1), and the dataset
scaffolds (day 3, written against real rows of nebius/SWE-agent-trajectories
and nvidia/Open-SWE-Traces): SWE-agent text commands, SWE-agent / OpenHands
function tools, OpenCode and mini-swe-agent. Unknown tool names map to
``other`` with effect ``UNKNOWN`` and are counted by the ingesters.

The ``effect`` assigned here is a *conservative default label recorded at
ingest*. It is not the security boundary: ``lookahead.effects`` (day 8) makes
the speculation decision, and anything not certainly read-only here is
``UNKNOWN``. In particular every shell command and every MCP tool is
``UNKNOWN`` until the day-8 classifier and annotations are in place.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lookahead.ltf.canonical import shell_tokens, split_simple_commands
from lookahead.ltf.schema import CanonicalTool, Effect

T = CanonicalTool

# --------------------------------------------------------------------------
# Claude Code built-in tools
# --------------------------------------------------------------------------

#: Claude Code built-in tool name -> canonical tool. ``Bash`` is resolved by
#: :func:`classify_shell`; ``mcp__*`` names by :func:`classify_mcp`.
CLAUDE_CODE_TOOLS: dict[str, CanonicalTool] = {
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

#: Conservative default effects for Claude Code built-ins. Missing = UNKNOWN.
CLAUDE_CODE_EFFECTS: dict[str, Effect] = {
    "Read": Effect.LOCAL_READ,
    "NotebookRead": Effect.LOCAL_READ,
    "Glob": Effect.LOCAL_READ,
    "Grep": Effect.LOCAL_READ,
    "LS": Effect.LOCAL_READ,
    "Write": Effect.LOCAL_WRITE,
    "Edit": Effect.LOCAL_WRITE,
    "MultiEdit": Effect.LOCAL_WRITE,
    "NotebookEdit": Effect.LOCAL_WRITE,
    "WebFetch": Effect.NET_READ_UNTRUSTED,
    "WebSearch": Effect.NET_READ_UNTRUSTED,
}

#: Label-only argument fields dropped from ``args_canonical`` per tool.
CLAUDE_CODE_VOLATILE: dict[str, frozenset[str]] = {
    "Bash": frozenset({"description"}),
    "Task": frozenset({"description"}),
    "Agent": frozenset({"description"}),
}


@dataclass(frozen=True)
class ToolMapping:
    tool: CanonicalTool
    server: str
    effect: Effect
    targets: tuple[str, ...] = field(default=())


def map_claude_code(tool_raw: str, args: object) -> ToolMapping:
    """Map a Claude Code tool call to the canonical vocabulary."""
    if tool_raw.startswith("mcp__"):
        server, tool = classify_mcp(tool_raw)
        return ToolMapping(tool=tool, server=server, effect=Effect.UNKNOWN)
    if tool_raw == "Bash":
        cmd = args.get("command") if isinstance(args, dict) else None
        sc = classify_shell(cmd if isinstance(cmd, str) else "")
        return ToolMapping(
            tool=sc.tool, server="builtin", effect=Effect.UNKNOWN, targets=sc.targets
        )
    tool = CLAUDE_CODE_TOOLS.get(tool_raw, T.OTHER)
    effect = CLAUDE_CODE_EFFECTS.get(tool_raw, Effect.UNKNOWN)
    return ToolMapping(tool=tool, server="builtin", effect=effect)


# --------------------------------------------------------------------------
# MCP tools
# --------------------------------------------------------------------------

_MCP_READ_VERBS: frozenset[str] = frozenset(
    {
        "get",
        "list",
        "search",
        "read",
        "fetch",
        "find",
        "query",
        "describe",
        "show",
        "view",
        "lookup",
        "count",
        "status",
    }
)


def classify_mcp(tool_raw: str) -> tuple[str, CanonicalTool]:
    """Split ``mcp__<server>__<tool>`` and label it read or write by verb.

    The label is a vocabulary hint only; the effect stays UNKNOWN until MCP
    annotations are read (day 8).
    """
    rest = tool_raw[len("mcp__") :] if tool_raw.startswith("mcp__") else tool_raw
    server, sep, name = rest.partition("__")
    if not sep:
        server, name = "unknown", rest
    verb = name.replace("-", "_").split("_", 1)[0].lower()
    return server, (T.MCP_READ if verb in _MCP_READ_VERBS else T.MCP_WRITE)


# --------------------------------------------------------------------------
# Shell commands
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ShellClass:
    tool: CanonicalTool
    targets: tuple[str, ...] = ()


#: Read-only commands for the vocabulary label (mirrors the PRD 7.2 E0 list).
_READ_CMDS: frozenset[str] = frozenset(
    {"ls", "cat", "head", "tail", "wc", "rg", "grep", "find", "pwd", "which"}
)
_FIND_WRITE_FLAGS: frozenset[str] = frozenset(
    {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
)
_GIT_READ_SUBCMDS: frozenset[str] = frozenset(
    {"status", "diff", "log", "show", "blame", "ls-files", "rev-parse", "grep", "shortlog"}
)
_WRAPPERS: frozenset[str] = frozenset({"time", "nice", "nohup", "command", "builtin", "exec"})
_TEST_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-k", "-m", "-c", "-p", "-o", "-n", "--deselect", "--ignore", "--rootdir", "--maxfail"}
)
_JS_RUNNERS: frozenset[str] = frozenset({"npm", "yarn", "pnpm", "bun"})
_LINTERS: frozenset[str] = frozenset(
    {"flake8", "pylint", "mypy", "pyright", "eslint", "golangci-lint", "shellcheck", "tsc"}
)
_BUILD_CMDS: frozenset[str] = frozenset({"mvn", "gradle", "ninja", "cmake", "bazel"})


def _unwrap(argv: list[str]) -> list[str]:
    """Strip env assignments and wrappers (``uv run``, ``python -m`` ...)."""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if (
            ("=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].isidentifier())
            or tok in _WRAPPERS
            or tok == "env"
        ):
            i += 1
        elif (tok == "timeout" and i + 1 < len(argv)) or (
            tok in {"uv", "poetry", "pdm", "hatch", "pipenv"} and argv[i + 1 : i + 2] == ["run"]
        ):
            i += 2
        elif tok in {"npx", "pnpx", "bunx"}:
            i += 1
        else:
            break
    rest = argv[i:]
    if len(rest) >= 3 and rest[0].startswith("python") and rest[1] == "-m":
        rest = rest[2:]
    return rest


def _positional(args: list[str]) -> tuple[str, ...]:
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in _TEST_VALUE_FLAGS:
            skip = True
            continue
        if not a.startswith("-"):
            out.append(a)
    return tuple(out)


def _classify_simple(argv: list[str]) -> tuple[CanonicalTool | None, tuple[str, ...]]:
    """Classify one simple command. ``None`` means "ignore" (e.g. ``cd``)."""
    argv = _unwrap(argv)
    if not argv:
        return None, ()
    prog = argv[0].rsplit("/", 1)[-1]
    args = argv[1:]
    if prog in {"cd", "pushd", "popd", "true", ":"}:
        return None, ()
    # Tests
    if prog in {"pytest", "py.test", "tox", "nox", "jest", "vitest", "mocha", "ctest"}:
        return T.RUN_TESTS, _positional(args)
    if prog == "unittest":
        return T.RUN_TESTS, _positional(args)
    if prog in {"go", "cargo"} and args[:1] == ["test"]:
        return T.RUN_TESTS, _positional(args[1:])
    if prog in _JS_RUNNERS and args:
        script = args[1] if args[0] == "run" and len(args) > 1 else args[0]
        if script == "test" or script.startswith("test:"):
            return T.RUN_TESTS, _positional(args[2:] if args[0] == "run" else args[1:])
        if script == "build":
            return T.RUN_BUILD, ()
        if script == "lint":
            return T.RUN_LINT, ()
    if prog == "make":
        targets = _positional(args)
        if any(t == "test" or t.startswith("test") or t == "check" for t in targets):
            return T.RUN_TESTS, targets
        return T.RUN_BUILD, targets
    # Builds
    if prog in {"go", "cargo"} and args[:1] == ["build"]:
        return T.RUN_BUILD, ()
    if prog in _BUILD_CMDS or prog == "build":
        return T.RUN_BUILD, ()
    if prog == "uv" and args[:1] == ["build"]:
        return T.RUN_BUILD, ()
    # Lint (only forms that do not rewrite files)
    if prog == "ruff":
        if args[:1] == ["format"] and "--check" not in args:
            return T.RUN_SHELL_WRITE, ()
        if "--fix" in args:
            return T.RUN_SHELL_WRITE, ()
        return T.RUN_LINT, ()
    if prog in {"black", "prettier", "isort"}:
        return (T.RUN_LINT if "--check" in args else T.RUN_SHELL_WRITE), ()
    if prog in _LINTERS or (prog == "cargo" and args[:1] == ["clippy"]):
        return T.RUN_LINT, ()
    # Git
    if prog == "git":
        i = 0
        while i < len(args) and args[i] in {"-C", "-c", "--git-dir", "--work-tree", "--no-pager"}:
            i += 1 if args[i] == "--no-pager" else 2
        sub = args[i] if i < len(args) else ""
        rest = args[i + 1 :]
        if sub in _GIT_READ_SUBCMDS and not any(a.startswith("--output") for a in rest):
            return T.GIT_READ, ()
        if sub == "branch" and (not _positional(rest) or "--list" in rest):
            return T.GIT_READ, ()
        return T.GIT_WRITE, ()
    # Plain reads
    if prog in _READ_CMDS:
        if prog == "find" and any(a in _FIND_WRITE_FLAGS for a in args):
            return T.RUN_SHELL_WRITE, ()
        return T.RUN_SHELL_READ, ()
    return T.RUN_SHELL_WRITE, ()


def _has_file_redirect(tokens: list[str]) -> bool:
    for i, tok in enumerate(tokens):
        if ">" in tok:
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if tok.endswith(">&") and nxt.isdigit():
                continue
            if nxt == "/dev/null":
                continue
            return True
    return False


def classify_shell(cmd: str) -> ShellClass:
    """Label a shell command with a canonical tool (vocabulary only).

    Priority across simple commands: tests > build > lint > git write > shell
    write > git read / shell read. A file redirection or command substitution
    turns a read into a write.
    """
    tokens = shell_tokens(cmd)
    if tokens is None or not cmd.strip():
        return ShellClass(T.RUN_SHELL_WRITE)
    classes: list[tuple[CanonicalTool, tuple[str, ...]]] = []
    for simple in split_simple_commands(tokens):
        tool, targets = _classify_simple(_strip_redirects(simple))
        if tool is not None:
            classes.append((tool, targets))
    for wanted in (T.RUN_TESTS, T.RUN_BUILD, T.RUN_LINT):
        for tool, targets in classes:
            if tool == wanted:
                return ShellClass(tool, targets)
    risky = _has_file_redirect(tokens) or "$(" in cmd or "`" in cmd
    kinds = {tool for tool, _ in classes}
    if T.GIT_WRITE in kinds:
        return ShellClass(T.GIT_WRITE)
    if T.RUN_SHELL_WRITE in kinds or risky:
        return ShellClass(T.RUN_SHELL_WRITE)
    if kinds == {T.GIT_READ}:
        return ShellClass(T.GIT_READ)
    if kinds and kinds <= {T.GIT_READ, T.RUN_SHELL_READ}:
        return ShellClass(T.RUN_SHELL_READ)
    return ShellClass(T.RUN_SHELL_WRITE)


_REDIRECTS: frozenset[str] = frozenset({">", ">>", "<", ">&", "<&", ">|", "&>", "&>>", "<<<"})


def _strip_redirects(simple: list[str]) -> list[str]:
    """Drop redirection operators, their targets and a leading fd number."""
    out: list[str] = []
    skip = False
    for tok in simple:
        if skip:
            skip = False
            continue
        if tok in _REDIRECTS:
            if out and out[-1].isdigit():
                out.pop()
            skip = True
            continue
        out.append(tok)
    return out


# --------------------------------------------------------------------------
# Dataset scaffolds (day 3)
# --------------------------------------------------------------------------

#: SWE-agent 0.x special commands (text interface, nebius dataset).
SWE_AGENT_COMMANDS: dict[str, tuple[CanonicalTool, Effect]] = {
    "open": (T.READ_FILE, Effect.LOCAL_READ),
    "goto": (T.READ_FILE, Effect.LOCAL_READ),
    "scroll_up": (T.READ_FILE, Effect.LOCAL_READ),
    "scroll_down": (T.READ_FILE, Effect.LOCAL_READ),
    "search_dir": (T.SEARCH_TEXT, Effect.LOCAL_READ),
    "search_file": (T.SEARCH_TEXT, Effect.LOCAL_READ),
    "find_file": (T.SEARCH_FILES, Effect.LOCAL_READ),
    "create": (T.WRITE_FILE, Effect.LOCAL_WRITE),
    "edit": (T.EDIT_FILE, Effect.LOCAL_WRITE),
    "submit": (T.SUBMIT, Effect.UNKNOWN),
}

#: ``str_replace_editor`` (SWE-agent and OpenHands function tool) sub-commands.
EDITOR_COMMANDS: dict[str, tuple[CanonicalTool, Effect]] = {
    "view": (T.READ_FILE, Effect.LOCAL_READ),
    "create": (T.WRITE_FILE, Effect.LOCAL_WRITE),
    "str_replace": (T.EDIT_FILE, Effect.LOCAL_WRITE),
    "insert": (T.EDIT_FILE, Effect.LOCAL_WRITE),
    "undo_edit": (T.EDIT_FILE, Effect.LOCAL_WRITE),
}

#: Function-calling tool tables per scaffold. ``None`` = shell (classified by
#: :func:`classify_shell`), ``"editor"`` = :data:`EDITOR_COMMANDS`.
_Entry = tuple[CanonicalTool, Effect] | None | str
SCAFFOLD_TOOLS: dict[str, dict[str, _Entry]] = {
    "sweagent": {
        "bash": None,
        "str_replace_editor": "editor",
        "submit": (T.SUBMIT, Effect.UNKNOWN),
    },
    "openhands": {
        "execute_bash": None,
        "bash": None,
        "str_replace_editor": "editor",
        "finish": (T.SUBMIT, Effect.UNKNOWN),
        "think": (T.OTHER, Effect.UNKNOWN),
        "task_tracker": (T.TODO, Effect.UNKNOWN),
        "execute_ipython_cell": (T.RUN_SHELL_WRITE, Effect.UNKNOWN),
        "browser": (T.WEB_FETCH, Effect.UNKNOWN),
        "web_read": (T.WEB_FETCH, Effect.NET_READ_UNTRUSTED),
    },
    "opencode": {
        "bash": None,
        "read": (T.READ_FILE, Effect.LOCAL_READ),
        "list": (T.LIST_DIR, Effect.LOCAL_READ),
        "glob": (T.SEARCH_FILES, Effect.LOCAL_READ),
        "grep": (T.SEARCH_TEXT, Effect.LOCAL_READ),
        "edit": (T.EDIT_FILE, Effect.LOCAL_WRITE),
        "multiedit": (T.EDIT_FILE, Effect.LOCAL_WRITE),
        "patch": (T.EDIT_FILE, Effect.LOCAL_WRITE),
        "write": (T.WRITE_FILE, Effect.LOCAL_WRITE),
        "todowrite": (T.TODO, Effect.UNKNOWN),
        "todoread": (T.TODO, Effect.UNKNOWN),
        "task": (T.SUBAGENT, Effect.UNKNOWN),
        "webfetch": (T.WEB_FETCH, Effect.NET_READ_UNTRUSTED),
    },
    "minisweagent": {"bash": None},
}

#: Label-only argument fields per scaffold and tool.
SCAFFOLD_VOLATILE: dict[str, dict[str, frozenset[str]]] = {
    "claudecode": CLAUDE_CODE_VOLATILE,
    "opencode": {"bash": frozenset({"description"}), "task": frozenset({"description"})},
}


def _shell_mapping(args: object) -> ToolMapping:
    cmd = args.get("command") if isinstance(args, dict) else None
    sc = classify_shell(cmd if isinstance(cmd, str) else "")
    return ToolMapping(tool=sc.tool, server="builtin", effect=Effect.UNKNOWN, targets=sc.targets)


def map_scaffold_tool(scaffold: str, tool_raw: str, args: object) -> ToolMapping:
    """Map a function-calling tool of a dataset scaffold to the vocabulary.

    ``claudecode`` uses the Claude Code table; unknown scaffolds or tool names
    give ``other`` / ``UNKNOWN``.
    """
    if scaffold == "claudecode":
        return map_claude_code(tool_raw, args)
    entry = SCAFFOLD_TOOLS.get(scaffold, {}).get(tool_raw, (T.OTHER, Effect.UNKNOWN))
    if entry is None:
        return _shell_mapping(args)
    if entry == "editor":
        sub = args.get("command") if isinstance(args, dict) else None
        tool, effect = EDITOR_COMMANDS.get(str(sub), (T.OTHER, Effect.UNKNOWN))
        return ToolMapping(tool=tool, server="builtin", effect=effect)
    assert isinstance(entry, tuple)
    return ToolMapping(tool=entry[0], server="builtin", effect=entry[1])


def is_known_scaffold_tool(scaffold: str, tool_raw: str) -> bool:
    """Whether ``tool_raw`` has an explicit entry for ``scaffold``."""
    if scaffold == "claudecode":
        return tool_raw in CLAUDE_CODE_TOOLS or tool_raw == "Bash" or tool_raw.startswith("mcp__")
    return tool_raw in SCAFFOLD_TOOLS.get(scaffold, {})


def map_swe_agent_command(tool_raw: str, args: object) -> ToolMapping:
    """Map a SWE-agent text-interface command (``tool_raw`` = command word,
    or ``bash`` for a plain shell command)."""
    if tool_raw == "bash":
        return _shell_mapping(args)
    tool, effect = SWE_AGENT_COMMANDS.get(tool_raw, (T.OTHER, Effect.UNKNOWN))
    return ToolMapping(tool=tool, server="builtin", effect=effect)
