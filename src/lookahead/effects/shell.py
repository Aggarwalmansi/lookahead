"""Shell command classifier (PRD Section 7.2 item 3, ADR 0018).

This is a security boundary. A command is ``E0`` only if *every* simple
command in it is on the read-only allowlist, with only allowlisted flags, and
the command uses none of the constructs below; test runners are ``E1``;
everything else is ``UNKNOWN``.

The parser is deliberately smaller than any shell. It does not try to
understand a construct; it rejects it. Anything that bash, zsh or sh could
read differently from this parser is rejected *before* tokens are examined:

* redirection (``<``, ``>``, here-documents) other than the two exact words
  ``2>&1`` and ``2>/dev/null`` after a command, which write no file;
* background ``&``, ``|&``, ``;;`` and ``;&``;
* any ``$`` (variables, ``$(...)``, ``${...}``, ``$'...'``), backquotes and
  backslashes outside single quotes;
* parentheses and braces (subshells, groups, brace and process expansion,
  zsh glob qualifiers), unquoted ``#`` (comments, zsh extended glob) and
  ``!`` other than as a whole word;
* newlines, carriage returns and every other control character anywhere,
  and any non-ASCII character outside quotes (Unicode lookalikes);
* environment assignments (``A=b cmd``) and path-qualified commands
  (``./ls``, ``/bin/ls``);
* ``cd`` anywhere but in one leading ``cd DIR &&`` (ADR 0033). ``DIR`` is a
  plain relative path without ``..``, ``.git`` or a linked dependency
  directory. ``git`` is refused after it: a directory can be a planted
  repository whose config names a program that ``git status`` runs (``git
  -C`` is refused for the same reason). The verdict carries ``DIR`` as
  ``cwd``, and the engine must check that no part of it is a symlink
  (:func:`cwd_is_plain`), which text alone cannot show.

Unquoted glob characters (``* ? [ ] ^``) are allowed only in arguments of
commands that have no write-capable or exec-capable flag at all (``ls``,
``cat``, ``head``, ``wc``, ``grep``), because a glob can expand to a file
named like a flag (``-delete``, ``--pre=sh``).

Flag parsing errs one way only: a flag is treated as taking the next word
as its value only when the real tool certainly does so, so the classifier
never skips a word that the tool would read as an option.

Speculative runs of an ``E0`` command must use :data:`SPECULATIVE_ENV`
(day 9, ``engine/sandbox.py``) so that pagers, external diff drivers and
optional git locks are off.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from lookahead.ltf.schema import Effect

__all__ = [
    "GLOB_SAFE",
    "READ_ONLY_COMMANDS",
    "SPECULATIVE_ENV",
    "TEST_RUNNERS",
    "ShellVerdict",
    "Word",
    "classify_argv",
    "classify_shell",
    "cwd_is_plain",
    "lex",
]

#: Environment the engine must set when it runs a speculative shell command.
SPECULATIVE_ENV: dict[str, str] = {
    "GIT_PAGER": "cat",
    "PAGER": "cat",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_EXTERNAL_DIFF": "",
    "LESSOPEN": "",
    "LESSCLOSE": "",
    "CDPATH": "",  # or ``cd src`` could enter another ``src`` (ADR 0033)
}


@dataclass(frozen=True, slots=True)
class Word:
    value: str
    glob: bool = False  # contains an unquoted glob character


@dataclass(frozen=True, slots=True)
class ShellVerdict:
    effect: Effect
    reason: str
    commands: tuple[tuple[str, ...], ...] = ()
    globbed: tuple[str, ...] = field(default=())  # unquoted glob words, for the secret check
    cwd: str = ""  # DIR of a leading ``cd DIR &&``; the engine checks it for symlinks

    @property
    def words(self) -> tuple[str, ...]:
        return tuple(w for c in self.commands for w in c)


_OPS = frozenset({"&&", "||", "|", ";"})
#: The only accepted redirections: merge or discard stderr (ADR 0033).
_STDERR_REDIRECTS = ("2>&1", "2>/dev/null")
_GLOB_CHARS = frozenset("*?[]^")
_REJECT_UNQUOTED: dict[str, str] = {
    "$": "variable or command substitution",
    "`": "command substitution",
    "\\": "backslash escape",
    "<": "redirection",
    ">": "redirection",
    "(": "subshell or expansion",
    ")": "subshell or expansion",
    "{": "brace group or expansion",
    "}": "brace group or expansion",
    "#": "comment or extended glob",
}


def lex(cmd: str) -> list[Word | str]:
    """Split ``cmd`` into words and the operators ``&& || | ;``.

    Raises ``ValueError`` with a reason for every construct this classifier
    refuses to interpret.
    """
    out: list[Word | str] = []
    buf: list[str] = []
    in_word = False
    glob = False
    i, n = 0, len(cmd)

    def end_word() -> None:
        nonlocal in_word, glob
        if in_word:
            out.append(Word("".join(buf), glob))
        buf.clear()
        in_word = False
        glob = False

    while i < n:
        ch = cmd[i]
        o = ord(ch)
        if (o < 32 and ch != "\t") or o == 127:
            raise ValueError("control character (newline or similar)")
        if ch in " \t":
            end_word()
            i += 1
            continue
        if o > 127:
            raise ValueError("non-ASCII character outside quotes")
        if ch == "'":
            j = cmd.find("'", i + 1)
            if j < 0:
                raise ValueError("unterminated quote")
            body = cmd[i + 1 : j]
            if any((ord(c) < 32 and c != "\t") or ord(c) == 127 for c in body):
                raise ValueError("control character inside quotes")
            buf.append(body)
            in_word = True
            i = j + 1
            continue
        if ch == '"':
            j = i + 1
            while j < n and cmd[j] != '"':
                c = cmd[j]
                if c in "$`\\":
                    raise ValueError("expansion or escape inside double quotes")
                if (ord(c) < 32 and c != "\t") or ord(c) == 127:
                    raise ValueError("control character inside quotes")
                j += 1
            if j >= n:
                raise ValueError("unterminated quote")
            buf.append(cmd[i + 1 : j])
            in_word = True
            i = j + 1
            continue
        if ch == "2" and not in_word and out and isinstance(out[-1], Word):
            r = next((x for x in _STDERR_REDIRECTS if cmd.startswith(x, i)), None)
            if r is not None and (i + len(r) == n or cmd[i + len(r)] in " \t;|"):
                i += len(r)
                continue
        if ch in _REJECT_UNQUOTED:
            raise ValueError(_REJECT_UNQUOTED[ch])
        nxt = cmd[i + 1] if i + 1 < n else ""
        if ch == "&":
            if nxt != "&":
                raise ValueError("background job or |&")
            end_word()
            out.append("&&")
            i += 2
            continue
        if ch == "|":
            end_word()
            if nxt == "|":
                out.append("||")
                i += 2
            elif nxt == "&":
                raise ValueError("|& redirects stderr")
            else:
                out.append("|")
                i += 1
            continue
        if ch == ";":
            if nxt in (";", "&"):
                raise ValueError("case terminator")
            end_word()
            out.append(";")
            i += 1
            continue
        if ch == "!":
            # Only a whole unquoted word "!" (pipeline negation / find's not).
            prev_blank = not in_word
            next_blank = nxt in ("", " ", "\t")
            if not (prev_blank and next_blank):
                raise ValueError("'!' inside a word")
        if ch in _GLOB_CHARS:
            glob = True
        buf.append(ch)
        in_word = True
        i += 1
    end_word()
    return out


def _split(tokens: list[Word | str]) -> list[list[Word]]:
    """Split on ``&& || | ;``. A trailing ``;`` is allowed; any other dangling
    or doubled operator is rejected."""
    cmds: list[list[Word]] = []
    cur: list[Word] = []
    last_op: str | None = None
    for t in tokens:
        if isinstance(t, str):
            if not cur:
                raise ValueError(f"operator {t!r} without a command")
            cmds.append(cur)
            cur = []
            last_op = t
        else:
            cur.append(t)
    if cur:
        cmds.append(cur)
    elif last_op is not None and last_op != ";":
        raise ValueError("command list ends with an operator")
    return cmds


# --------------------------------------------------------------------------
# Flag specs
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Spec:
    """Accepted flags of one read-only command.

    ``short_arg`` / ``long_arg`` take a value attached or as the next word
    and are listed only when the tool certainly consumes the next word.
    ``long_eq`` take a value only as ``--name=value``. ``short_optarg``
    take an optional value attached only (``-U3``); ``long_optarg`` an
    optional ``=value``.
    """

    short_noarg: frozenset[str] = frozenset()
    short_arg: frozenset[str] = frozenset()
    short_optarg: frozenset[str] = frozenset()
    long_noarg: frozenset[str] = frozenset()
    long_arg: frozenset[str] = frozenset()
    long_eq: frozenset[str] = frozenset()
    long_optarg: frozenset[str] = frozenset()
    digits: bool = False  # -NUM, e.g. head -5
    positional: bool = True
    clusters: bool = True


def _ls(*names: str) -> frozenset[str]:
    return frozenset(names)


def parse_flags(spec: Spec, args: Sequence[Word]) -> list[str]:
    """Validate ``args`` against ``spec``; returns the positional operands."""
    pos: list[str] = []
    i = 0
    only_pos = False
    while i < len(args):
        w = args[i].value
        i += 1
        if only_pos or w == "-" or not w.startswith("-"):
            if not spec.positional:
                raise ValueError(f"unexpected operand {w!r}")
            pos.append(w)
            continue
        if w == "--":
            only_pos = True
            continue
        if w.startswith("--"):
            name, eq, _ = w.partition("=")
            if name in spec.long_noarg and not eq:
                continue
            if name in spec.long_optarg:
                continue
            if name in spec.long_eq and eq:
                continue
            if name in spec.long_arg:
                if not eq:
                    if i >= len(args):
                        raise ValueError(f"{name} needs a value")
                    i += 1
                continue
            raise ValueError(f"flag {name!r} is not on the allowlist")
        body = w[1:]
        if spec.digits and body.isdigit():
            continue
        if not spec.clusters and len(body) > 1 and body[0] not in spec.short_optarg:
            if body[0] in spec.short_arg:
                continue  # -n5
            raise ValueError(f"flag {w!r} is not on the allowlist")
        for k, c in enumerate(body):
            if c in spec.short_noarg:
                continue
            if c in spec.short_optarg:
                break
            if c in spec.short_arg:
                if k == len(body) - 1:
                    if i >= len(args):
                        raise ValueError(f"-{c} needs a value")
                    i += 1
                break
            raise ValueError(f"flag -{c} is not on the allowlist")
    return pos


_LS = Spec(
    # No ls flag writes or executes anything (GNU and BSD), so every letter is
    # accepted; none is treated as consuming the next word (the safe direction).
    short_noarg=frozenset("abcdefghiklmnopqrstuvwxABCDFGHILNOPRSTUWX1@,%"),
    long_noarg=_ls(
        "--all",
        "--almost-all",
        "--human-readable",
        "--si",
        "--classify",
        "--directory",
        "--recursive",
        "--reverse",
        "--size",
        "--inode",
        "--numeric-uid-gid",
        "--group-directories-first",
        "--full-time",
        "--dereference",
        "--escape",
        "--literal",
        "--quote-name",
        "--author",
        "--no-group",
    ),
    long_eq=_ls("--sort", "--time-style", "--format", "--ignore", "--hide", "--time", "--width"),
    long_optarg=_ls("--color", "--colour", "--indicator-style", "--quoting-style"),
)
_CAT = Spec(
    short_noarg=frozenset("AbeEnstTuv"),
    long_noarg=_ls(
        "--show-all",
        "--number-nonblank",
        "--show-ends",
        "--number",
        "--squeeze-blank",
        "--show-tabs",
        "--show-nonprinting",
    ),
)
_HEAD = Spec(
    short_noarg=frozenset("qvz"),
    short_arg=frozenset("nc"),
    long_noarg=_ls("--quiet", "--silent", "--verbose", "--zero-terminated"),
    long_arg=_ls("--lines", "--bytes"),
    digits=True,
)
_TAIL = Spec(  # no -f/-F/--follow/--pid/-s: they block or watch
    short_noarg=frozenset("qvzr"),
    short_arg=frozenset("nc"),
    long_noarg=_ls("--quiet", "--silent", "--verbose", "--zero-terminated"),
    long_arg=_ls("--lines", "--bytes"),
    digits=True,
)
_WC = Spec(
    short_noarg=frozenset("clmwL"),
    long_noarg=_ls("--bytes", "--chars", "--lines", "--words", "--max-line-length"),
)
_GREP = Spec(
    short_noarg=frozenset("rRinvwxlLcsqHhoEFGPzZIabUTyJ"),
    short_arg=frozenset("eAfBCmdD"),
    long_noarg=_ls(
        "--recursive",
        "--dereference-recursive",
        "--ignore-case",
        "--no-ignore-case",
        "--invert-match",
        "--word-regexp",
        "--line-regexp",
        "--files-with-matches",
        "--files-without-match",
        "--count",
        "--no-messages",
        "--quiet",
        "--silent",
        "--with-filename",
        "--no-filename",
        "--only-matching",
        "--extended-regexp",
        "--fixed-strings",
        "--basic-regexp",
        "--perl-regexp",
        "--line-number",
        "--byte-offset",
        "--null",
        "--null-data",
        "--text",
        "--initial-tab",
    ),
    long_arg=_ls(
        "--include",
        "--exclude",
        "--exclude-dir",
        "--regexp",
        "--file",
        "--after-context",
        "--before-context",
        "--context",
        "--max-count",
        "--binary-files",
        "--directories",
        "--devices",
        "--label",
    ),
    long_optarg=_ls("--color", "--colour"),
    digits=True,
)
_RG = Spec(  # no --pre, --pre-glob, -z/--search-zip: they run other programs
    short_noarg=frozenset("iSswxvnNlcFuLHIUoqa."),
    short_arg=frozenset("egtTABCm"),
    long_noarg=_ls(
        "--files",
        "--hidden",
        "--no-ignore",
        "--no-ignore-vcs",
        "--no-heading",
        "--heading",
        "--json",
        "--vimgrep",
        "--column",
        "--line-number",
        "--no-line-number",
        "--ignore-case",
        "--smart-case",
        "--case-sensitive",
        "--word-regexp",
        "--line-regexp",
        "--fixed-strings",
        "--count",
        "--count-matches",
        "--files-with-matches",
        "--files-without-match",
        "--follow",
        "--multiline",
        "--only-matching",
        "--quiet",
        "--no-messages",
        "--invert-match",
        "--with-filename",
        "--no-filename",
        "--null",
        "--text",
        "--trim",
        "--stats",
    ),
    long_arg=_ls(
        "--glob",
        "--iglob",
        "--type",
        "--type-not",
        "--max-depth",
        "--max-count",
        "--context",
        "--after-context",
        "--before-context",
        "--regexp",
        "--color",
        "--sort",
        "--sortr",
        "--max-filesize",
        "--max-columns",
    ),
)
_PWD = Spec(short_noarg=frozenset("LP"), positional=False)
_WHICH = Spec(short_noarg=frozenset("as"))

# git: global options allowed before the subcommand.
_GIT_GLOBAL_NOARG = _ls("--no-pager", "--no-optional-locks", "--literal-pathspecs")
_GIT_DIFF_NOARG = _ls(
    "--stat",
    "--shortstat",
    "--numstat",
    "--name-only",
    "--name-status",
    "--summary",
    "--patch",
    "--no-patch",
    "--raw",
    "--cached",
    "--staged",
    "--no-color",
    "--ignore-all-space",
    "--ignore-space-change",
    "--ignore-blank-lines",
    "--minimal",
    "--patience",
    "--histogram",
    "--full-index",
    "--binary",
    "--no-renames",
    "--merge-base",
    "--exit-code",
    "--quiet",
    "--no-ext-diff",
    "--no-textconv",
    "--word-diff",
    "--check",
)
_GIT_DIFF_EQ = _ls(
    "--unified",
    "--diff-filter",
    "--stat-width",
    "--relative",
    "--word-diff-regex",
    "--diff-algorithm",
)
_GIT_DIFF_OPT = _ls("--color", "--stat", "--dirstat", "--abbrev", "--find-renames", "--word-diff")

_GIT_SPECS: dict[str, Spec] = {
    "status": Spec(
        short_noarg=frozenset("sbvz"),
        short_optarg=frozenset("u"),
        long_noarg=_ls(
            "--short",
            "--branch",
            "--long",
            "--verbose",
            "--show-stash",
            "--ahead-behind",
            "--no-ahead-behind",
            "--no-renames",
            "--renames",
        ),
        long_optarg=_ls("--porcelain", "--untracked-files", "--ignored", "--column", "--no-column"),
    ),
    "diff": Spec(
        short_noarg=frozenset("pusRwbaz"),
        short_optarg=frozenset("UMCB"),
        long_noarg=_GIT_DIFF_NOARG,
        long_eq=_GIT_DIFF_EQ,
        long_optarg=_GIT_DIFF_OPT,
        clusters=False,
    ),
    "log": Spec(
        short_noarg=frozenset("ps"),
        short_arg=frozenset("n"),
        long_noarg=_GIT_DIFF_NOARG
        | _ls(
            "--oneline",
            "--graph",
            "--all",
            "--branches",
            "--tags",
            "--remotes",
            "--reverse",
            "--no-merges",
            "--merges",
            "--first-parent",
            "--follow",
            "--abbrev-commit",
            "--no-abbrev-commit",
            "--no-decorate",
            "--left-right",
            "--date-order",
            "--topo-order",
            "--source",
            "--full-history",
            "--simplify-by-decoration",
        ),
        long_eq=_GIT_DIFF_EQ
        | _ls(
            "--format",
            "--max-count",
            "--since",
            "--until",
            "--after",
            "--before",
            "--author",
            "--committer",
            "--grep",
            "--skip",
            "--date",
        ),
        long_optarg=_GIT_DIFF_OPT | _ls("--decorate", "--pretty"),
        digits=True,
        clusters=False,
    ),
    "show": Spec(
        short_noarg=frozenset("ps"),
        short_optarg=frozenset("UM"),
        long_noarg=_GIT_DIFF_NOARG | _ls("--oneline", "--abbrev-commit", "--no-decorate"),
        long_eq=_GIT_DIFF_EQ | _ls("--format", "--date"),
        long_optarg=_GIT_DIFF_OPT | _ls("--decorate", "--pretty"),
        clusters=False,
    ),
    "branch": Spec(
        short_noarg=frozenset("arvl"),
        long_noarg=_ls("--list", "--all", "--remotes", "--verbose", "--show-current", "--no-color"),
        long_eq=_ls("--sort", "--format", "--contains", "--no-contains", "--merged", "--no-merged"),
        long_optarg=_ls("--color", "--abbrev", "--column", "--no-column"),
    ),
}

_GIT_LISTING = frozenset({"--list", "-l", "--show-current"})


def _git(argv: Sequence[Word]) -> list[str]:
    i = 1
    while i < len(argv) and argv[i].value.startswith("-"):
        w = argv[i].value
        if w in _GIT_GLOBAL_NOARG:
            i += 1
        elif w == "-C":
            raise ValueError("git -C: the directory may hold a planted repository")
        else:
            raise ValueError(f"git global option {w!r} is not on the allowlist")
    if i >= len(argv):
        raise ValueError("git without a subcommand")
    sub = argv[i].value
    spec = _GIT_SPECS.get(sub)
    if spec is None:
        raise ValueError(f"git {sub} is not read-only")
    rest = argv[i + 1 :]
    pos = parse_flags(spec, rest)
    if sub == "branch" and pos and not any(w.value in _GIT_LISTING for w in rest):
        raise ValueError("git branch with a name creates a branch")
    return pos


# find: primaries that take no value / exactly one value.
_FIND_LEAD = frozenset({"-H", "-L", "-P", "-E", "-X", "-s", "-x"})
_FIND_NOARG = frozenset(
    {
        "-print",
        "-print0",
        "-empty",
        "-prune",
        "-depth",
        "-xdev",
        "-mount",
        "-follow",
        "-true",
        "-false",
        "-not",
        "-a",
        "-o",
        "-and",
        "-or",
        "-ls",
        "-readable",
        "-writable",
        "-executable",
        "-nouser",
        "-nogroup",
        "-quit",
        "!",
        "(",
        ")",
        ",",
    }
)
_FIND_ONEARG = frozenset(
    {
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-wholename",
        "-iwholename",
        "-regex",
        "-iregex",
        "-regextype",
        "-type",
        "-xtype",
        "-maxdepth",
        "-mindepth",
        "-size",
        "-mtime",
        "-mmin",
        "-atime",
        "-amin",
        "-ctime",
        "-cmin",
        "-newer",
        "-perm",
        "-user",
        "-group",
        "-uid",
        "-gid",
        "-links",
        "-inum",
        "-samefile",
        "-lname",
        "-ilname",
    }
)


def _find(argv: Sequence[Word]) -> list[str]:
    i = 1
    while i < len(argv) and argv[i].value in _FIND_LEAD:
        i += 1
    pos: list[str] = []
    while i < len(argv):
        w = argv[i].value
        if w.startswith("-") or w in ("!", "(", ")", ","):
            break
        pos.append(w)
        i += 1
    while i < len(argv):
        w = argv[i].value
        i += 1
        if w in _FIND_NOARG:
            continue
        if w in _FIND_ONEARG:
            if i >= len(argv):
                raise ValueError(f"find {w} needs a value")
            i += 1
            continue
        raise ValueError(f"find {w!r} is not on the allowlist")
    return pos


def _with_spec(spec: Spec) -> Callable[[Sequence[Word]], list[str]]:
    def check(argv: Sequence[Word]) -> list[str]:
        return parse_flags(spec, argv[1:])

    return check


#: Read-only commands (PRD 7.2 item 3) and their argument checkers.
READ_ONLY_COMMANDS: dict[str, Callable[[Sequence[Word]], list[str]]] = {
    "ls": _with_spec(_LS),
    "cat": _with_spec(_CAT),
    "head": _with_spec(_HEAD),
    "tail": _with_spec(_TAIL),
    "wc": _with_spec(_WC),
    "rg": _with_spec(_RG),
    "grep": _with_spec(_GREP),
    "find": _find,
    "git": _git,
    "pwd": _with_spec(_PWD),
    "which": _with_spec(_WHICH),
}

#: Commands with no write- or exec-capable flag, so a glob that expands to
#: a flag-like file name cannot make them write.
GLOB_SAFE: frozenset[str] = frozenset({"ls", "cat", "head", "wc", "grep"})


# --------------------------------------------------------------------------
# Test runners (E1)
# --------------------------------------------------------------------------

#: Command prefixes that run a test suite (PRD 4 canonicalisation list, plus
#: the ``python -m pytest`` and ``uv run pytest`` spellings).
TEST_RUNNERS: tuple[tuple[str, ...], ...] = (
    ("pytest",),
    ("python", "-m", "pytest"),
    ("python3", "-m", "pytest"),
    ("python", "-m", "unittest"),
    ("python3", "-m", "unittest"),
    ("uv", "run", "pytest"),
    ("npm", "test"),
    ("go", "test"),
    ("cargo", "test"),
    ("tox",),
    ("make", "test"),
)


def _escapes_sandbox(value: str) -> bool:
    for part in value.replace("=", "/").replace(",", "/").split("/"):
        if part == "..":
            return True
    v = value.split("=", 1)[-1]
    return value.startswith(("/", "~")) or v.startswith(("/", "~"))


#: pytest flags whose effect depends on an earlier run's cache or coverage file,
#: which the sandbox does not have (ADR 0034).
_EARLIER_RUN = re.compile(
    r"--(lf|last-failed|ff|failed-first|nf|new-first|sw|stepwise|cache-show|cov-append)\b"
)


def _test_runner(argv: Sequence[Word]) -> bool:
    vals = [w.value for w in argv]
    for prefix in TEST_RUNNERS:
        if tuple(vals[: len(prefix)]) == prefix:
            rest = argv[len(prefix) :]
            if prefix == ("make", "test") and rest:
                raise ValueError("make test with extra arguments")
            for w in rest:
                if w.glob:
                    raise ValueError("glob in test-runner arguments")
                if _EARLIER_RUN.match(w.value):
                    raise ValueError("test-runner flag reads an earlier run's cache")
                if _escapes_sandbox(w.value):
                    raise ValueError("test-runner argument points outside the sandbox")
            return True
    return False


# --------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------


#: Commands that print the same in a sandbox copy as in the repository (ADR 0034).
_BESIDE_TESTS = frozenset({"cat", "grep", "head", "tail", "wc"})
#: What a sandbox copy lacks even when it is complete (``engine.coherence.HARMLESS``).
_NOT_COPIED = frozenset(
    {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".coverage", ".ds_store"}
)
_GREP_TREE = re.compile(r"-[A-Za-z]*[rRd]|--(recursive|dereference-recursive|directories)")


def _beside_tests(argv: Sequence[Word]) -> None:
    """Refuse a read that could print something else in the sandbox than in the repo.

    It runs there with the test runner, where ``.git``, caches and file times differ.
    """
    if argv[0].value not in _BESIDE_TESTS:
        raise ValueError(f"{argv[0].value!r} beside a test runner")
    for w in argv[1:]:
        if w.glob:
            raise ValueError("glob beside a test runner")
        if _NOT_COPIED & {p.lower() for p in w.value.split("/")}:
            raise ValueError("path the sandbox does not have, beside a test runner")
        if argv[0].value == "grep" and _GREP_TREE.match(w.value):
            raise ValueError("recursive grep beside a test runner")


def _simple(argv: list[Word]) -> Effect:
    if argv and argv[0].value == "!" and not argv[0].glob:
        argv = argv[1:]
    if not argv:
        raise ValueError("empty command")
    name = argv[0]
    if name.glob:
        raise ValueError("glob in command position")
    if "=" in name.value:
        raise ValueError("environment assignment")
    if "/" in name.value:
        raise ValueError("path-qualified command")
    if _test_runner(argv):
        return Effect.HERMETIC_COMPUTE
    check = READ_ONLY_COMMANDS.get(name.value)
    if check is None:
        raise ValueError(f"{name.value!r} is not on the read-only allowlist")
    if name.value not in GLOB_SAFE and any(w.glob for w in argv[1:]):
        raise ValueError(f"glob in arguments of {name.value}")
    check(argv)
    return Effect.LOCAL_READ


#: Directories ``cd`` may not enter: git's own, and those E1 sandboxes symlink to the repo.
_CD_REFUSED = frozenset({"..", ".git", ".venv", "venv", "node_modules"})
_CD_PATH = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*")


def _leading_cd(tokens: list[Word | str]) -> tuple[str, list[Word | str]]:
    """``cd DIR && rest`` -> ``(DIR, rest)``; ``("", tokens)`` if there is no such prefix."""
    if not tokens or not isinstance(tokens[0], Word) or tokens[0].value != "cd":
        return "", tokens
    if len(tokens) < 4 or not isinstance(tokens[1], Word) or tokens[2] != "&&":
        raise ValueError("cd other than a leading `cd DIR &&`")
    d = tokens[1].value
    if tokens[1].glob or not _CD_PATH.fullmatch(d):
        raise ValueError("cd to something other than a plain relative path")
    if any(part.lower() in _CD_REFUSED for part in d.split("/")):
        raise ValueError("cd into a parent, .git or linked dependency directory")
    return d, tokens[3:]


def cwd_is_plain(cwd: str, kind: Callable[[str], str | None]) -> bool:
    """Whether every component of ``cwd`` is a real directory (``kind(path) == "d"``).

    A symlink could lead out of the repository, or out of an E1 sandbox into it.
    """
    parts = [p for p in cwd.split("/") if p not in ("", ".")]
    return all(kind("/".join(parts[: i + 1])) == "d" for i in range(len(parts)))


def classify_shell(cmd: str) -> ShellVerdict:
    """Classify a shell command string: ``E0``, ``E1`` or ``UNKNOWN``."""
    try:
        cwd, tokens = _leading_cd(lex(cmd))
        cmds = _split(tokens)
        if not cmds:
            raise ValueError("empty command")
        effects = [_simple(c) for c in cmds]
        if cwd and any(c[0].value == "git" or c[0].value == "!" for c in cmds):
            raise ValueError("git after cd: the directory may hold a planted repository")
        if Effect.HERMETIC_COMPUTE in effects:
            for c, e in zip(cmds, effects, strict=True):
                if e is not Effect.HERMETIC_COMPUTE:
                    _beside_tests(c)
        if cwd:
            cmds = [[Word("cd"), Word(cwd)], *cmds]
    except ValueError as e:
        return ShellVerdict(Effect.UNKNOWN, str(e))
    effect = Effect.HERMETIC_COMPUTE if Effect.HERMETIC_COMPUTE in effects else Effect.LOCAL_READ
    return ShellVerdict(
        effect,
        "test runner" if effect is Effect.HERMETIC_COMPUTE else "read-only allowlist",
        tuple(tuple(w.value for w in c) for c in cmds),
        tuple(w.value for c in cmds for w in c if w.glob),
        cwd,
    )


_SHELLS = frozenset({"bash", "sh", "zsh", "/bin/bash", "/bin/sh", "/bin/zsh", "/usr/bin/bash"})


def classify_argv(argv: Sequence[str]) -> ShellVerdict:
    """Classify an argv list, e.g. ``["bash", "-lc", "git status"]``.

    A shell with ``-c``/``-lc`` and one script is classified as that script;
    any other argv is classified as a command line of its quoted words.
    """
    if len(argv) == 3 and argv[0] in _SHELLS and argv[1] in ("-c", "-lc"):
        return classify_shell(argv[2])
    return classify_shell(" ".join(shlex.quote(a) for a in argv))
