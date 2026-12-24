"""Lattice, shell classifier cases, MCP annotations, taint, config and policy (PRD 7)."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.clock import VirtualClock
from lookahead.effects import lattice
from lookahead.effects.annotations import hint_floor, trusted_class
from lookahead.effects.classify import Classification, Classifier, ServerRef
from lookahead.effects.config import Budgets, EffectsConfig, Mode, load_config
from lookahead.effects.lattice import RULES, Requirement, join, leq, parse_effect, speculable
from lookahead.effects.policy import BudgetMeter, Policy
from lookahead.effects.shell import classify_argv, classify_shell, cwd_is_plain, lex
from lookahead.effects.taint import (
    Origin,
    TaintTracker,
    is_secret_path,
    leaves,
    looks_like_url,
    secret_in,
    urls_in,
)
from lookahead.engine.types import BUILTIN_PACKAGE, BUILTIN_SERVER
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
effects = st.sampled_from(list(Effect))

# --------------------------------------------------------------------------
# Lattice
# --------------------------------------------------------------------------


def test_order_matches_prd() -> None:
    chain = [E0, E1, E2, E3, E4, E5]
    for a, b in itertools.pairwise(chain):
        assert leq(a, b)
        assert not leq(b, a)
    assert leq(E5, U)
    assert leq(U, E5)
    assert lattice.rank(U) == lattice.rank(E5) == 5


def test_speculation_rules_match_prd_table() -> None:
    assert RULES[E0].requirement is Requirement.READ_SET
    assert RULES[E1].requirement is Requirement.SANDBOX
    assert RULES[E2].requirement is Requirement.UNTAINTED_ALLOWLISTED
    for e in (E3, E4, E5, U):
        assert RULES[e].requirement is Requirement.NEVER
        assert not speculable(e)
    assert RULES[E4].fence
    assert not any(RULES[e].fence for e in Effect if e is not E4)
    assert {E0, E1, E2} == lattice.SPECULABLE


@given(effects, effects, effects)
def test_join_is_a_semilattice(a: Effect, b: Effect, c: Effect) -> None:
    assert join(a, b) == join(b, a)
    assert join(join(a, b), c) == join(a, join(b, c))
    assert join(a, a) == a
    assert leq(a, join(a, b))
    assert leq(b, join(a, b))


@given(effects, effects)
def test_join_never_lowers(a: Effect, b: Effect) -> None:
    j = join(a, b)
    assert lattice.rank(j) == max(lattice.rank(a), lattice.rank(b))
    if U in (a, b):
        assert j is U


def test_join_empty_and_parse() -> None:
    assert join() is E0
    assert parse_effect("E2") is E2
    assert parse_effect("unknown") is U
    assert parse_effect("E4_LOCAL_WRITE") is E4
    assert parse_effect("local_read") is E0
    with pytest.raises(ValueError, match="unknown effect"):
        parse_effect("E9")


# --------------------------------------------------------------------------
# Shell classifier: named cases
# --------------------------------------------------------------------------

E0_CASES = [
    "ls",
    "ls -la src",
    "cat README.md | head -n 20",
    "grep -rn 'def main' src --include='*.py'",
    "grep -C 3 foo bar.txt",
    "rg -n -g '*.py' TODO",
    "rg --max-depth 2 foo",
    "find . -name '*.py' -not -path './.venv/*' -type f",
    "find src ! -name x",
    "find . '(' -name a -o -name b ')' -print",
    "git status --porcelain=v1 -uno",
    "git diff --cached --stat",
    "git diff HEAD~1 -- src/x.py",
    "cat f 2>&1",
    "ls -la 2>/dev/null | head -5",
    "grep -rn x src 2>&1 | tail -n 3",
    "ls 2>/dev/null; pwd",
    "cd src && ls",
    "cd src/pkg/ && cat a.py | head -20",
    "cd ./src && grep -rn x . 2>/dev/null",
    "cd src && ls || pwd",
    "git --no-pager show HEAD:README.md",
    "git log --format='%h %s' -n 10",
    "git log --pretty=oneline",
    "git branch --show-current",
    "git branch --list 'feat*'",
    "wc -l *.py",
    "tail -n +5 file",
    "head -c 100 f",
    "pwd",
    "which python3",
    "ls ;",
    "! ls",
    "cat 'file with spaces' \"другой.txt\"",
]
E1_CASES = [
    "pytest",
    "pytest -x -q tests/unit",
    "python -m pytest -k foo",
    "uv run pytest tests",
    "npm test",
    "go test ./...",
    "cargo test --release",
    "tox -e py311",
    "make test",
    "pytest -q; cat log.txt",
    "pytest -q | grep -c passed | wc -l",
    "pytest | tail -n 20",
    "python -m pytest tests/ -q 2>&1 | tail -5",
    "cd backend && pytest -q 2>&1 | grep -E 'passed|failed'",
    "python -m unittest",
    "python3 -m unittest discover -s tests -v",
    "python -m unittest tests.test_a.TestA.test_b 2>&1 | tail -20",
]
UNKNOWN_CASES = {
    "": "empty",
    "   ": "empty",
    "echo hi": "allowlist",
    "ls > out": "redirection",
    "cat < f": "redirection",
    "ls $(pwd)": "substitution",
    "ls `pwd`": "substitution",
    'ls "$HOME"': "inside double quotes",
    "ls \\; rm x": "backslash",
    "ls\nrm x": "control",
    "ls &": "background",
    "ls |& cat": "|&",
    "ls || ": "ends with an operator",
    "| ls": "without a command",
    "ls && && ls": "without a command",
    "ls 'unterminated": "unterminated",
    'ls "unterminated': "unterminated",
    "ls (x)": "subshell",
    "ls {a,b}": "brace",
    "ls # comment": "comment",
    "ls x!y": "'!' inside",
    "ls  -la": "non-ASCII",
    "A=1 ls": "environment assignment",
    "/bin/ls": "path-qualified",
    "* -la": "glob in command",
    "find . -delete": "-delete",
    "find . -exec rm {} ;": "brace",
    "find . -name": "needs a value",
    "find *": "glob in arguments",
    "git": "without a subcommand",
    "git push": "not read-only",
    "git -c x=y status": "global option",
    "git -C": "planted repository",
    "git -C sub log --oneline": "planted repository",
    "ls 2>out": "redirection",
    "ls 2>>out": "redirection",
    "ls 2>/dev/nullx": "redirection",
    "ls 2>/dev/null/../x": "redirection",
    "ls 2> /dev/null": "redirection",
    "ls >/dev/null": "redirection",
    "ls 1>&2": "redirection",
    "ls 2>&1x": "redirection",
    "ls 2>&12": "redirection",
    "ls 2>&-": "redirection",
    "ls f2>&1": "redirection",
    "ls ''2>&1": "redirection",
    "2>&1 ls": "redirection",
    "ls | 2>&1 cat": "redirection",
    "ls 2>&1&": "redirection",
    "ls 2>&1>out": "redirection",
    "ls 2>&1 >out": "redirection",
    "cd": "leading `cd DIR &&`",
    "cd src": "leading `cd DIR &&`",
    "cd src &&": "leading `cd DIR &&`",
    "cd src; ls": "leading `cd DIR &&`",
    "cd src || ls": "leading `cd DIR &&`",
    "cd a b && ls": "leading `cd DIR &&`",
    "cd -P src && ls": "leading `cd DIR &&`",
    "cd src && cd .. && ls": "'cd' is not",
    "ls && cd src && ls": "'cd' is not",
    "cd - && ls": "plain relative path",
    "cd +1 && ls": "plain relative path",
    "cd ~ && ls": "plain relative path",
    "cd ~root && ls": "plain relative path",
    "cd /tmp && ls": "plain relative path",
    "cd '' && ls": "plain relative path",
    "cd 'a b' && ls": "plain relative path",
    "cd s* && ls": "plain relative path",
    "cd .. && ls": "parent",
    "cd src/../.. && ls": "parent",
    "cd .git && ls": "parent",
    "cd sub/.GIT/hooks && ls": "parent",
    "cd node_modules/x && npm test": "linked dependency",
    "cd .venv && ls": "linked dependency",
    "cd evil && git status": "planted repository",
    "cd evil && ls && git log": "planted repository",
    "cd evil && ! git status": "planted repository",
    "cd src && rm x": "allowlist",
    "python -m unittest ../other": "outside the sandbox",
    "python -m unittest discover -s /tmp": "outside the sandbox",
    "python -m http.server": "allowlist",
    "pytest -q && git status": "'git' beside",
    "pytest && ! git status": "'!' beside",
    "ls -la && pytest": "'ls' beside",
    "find . -name x; pytest": "'find' beside",
    "pytest | rg x": "'rg' beside",
    "pytest && cat *": "glob beside",
    "pytest && cat .git/HEAD": "does not have",
    "pytest && cat a/__pycache__/x": "does not have",
    "pytest && grep -rn x .": "recursive grep",
    "pytest && grep -nR x .": "recursive grep",
    "pytest && grep --recursive x .": "recursive grep",
    "pytest --lf": "earlier run",
    "pytest -q --stepwise-skip": "earlier run",
    "pytest --last-failed-no-failures=none": "earlier run",
    "pytest --cov=x --cov-append": "earlier run",
    "python -m unittest_evil": "allowlist",
    "git branch new": "creates a branch",
    "git log --output=x": "allowlist",
    "git log --format x": "allowlist",
    "git diff -pw": "allowlist",
    "head -n": "needs a value",
    "rg -e": "needs a value",
    "tail -f log": "allowlist",
    "pwd x": "unexpected operand",
    "make test install": "extra arguments",
    "pytest --basetemp=/tmp/x": "outside the sandbox",
    "pytest ../other": "outside the sandbox",
    "pytest ~/x": "outside the sandbox",
    "pytest test_*.py": "glob in test-runner",
    "ls 'a\tb\x01'": "control character inside quotes",
    'ls "a\x01"': "control character inside quotes",
    "ls ;; ls": "case terminator",
}


@pytest.mark.parametrize("cmd", E0_CASES)
def test_shell_e0(cmd: str) -> None:
    v = classify_shell(cmd)
    assert v.effect is E0, (cmd, v.reason)


@pytest.mark.parametrize("cmd", E1_CASES)
def test_shell_e1(cmd: str) -> None:
    v = classify_shell(cmd)
    assert v.effect is E1, (cmd, v.reason)


@pytest.mark.parametrize(("cmd", "why"), sorted(UNKNOWN_CASES.items()))
def test_shell_unknown(cmd: str, why: str) -> None:
    v = classify_shell(cmd)
    assert v.effect is U, cmd
    assert why in v.reason, (cmd, v.reason)


def test_cd_verdict_carries_the_directory_and_its_words() -> None:
    v = classify_shell("cd a/b && cat x 2>&1")
    assert (v.cwd, v.commands) == ("a/b", (("cd", "a/b"), ("cat", "x")))
    assert classify_shell("ls").cwd == ""


def test_cwd_is_plain() -> None:
    kinds = {"a": "d", "a/b": "d", "a/f": "f", "link": "l", "link/b": "d"}
    for good in ("", ".", "./a", "a", "a/b", "a//b/"):
        assert cwd_is_plain(good, kinds.get), good
    for bad in ("a/f", "link", "link/b", "missing"):
        assert not cwd_is_plain(bad, kinds.get), bad


@pytest.mark.parametrize(
    ("tool", "cmd"),
    [
        ("run_command", "cat .env"),
        ("run_command", "grep x .env"),
        ("run_command", "cat .e*"),
        ("run_command", "cat .aws/config"),
        ("run_command", "cd .aws && cat config"),
        ("run_command", "cd home/.ssh && ls"),
        ("run_command", "cd conf && cat .env 2>/dev/null"),
        ("run_tests", "pytest .env"),
        ("run_tests", "pytest -q; cat .env"),
    ],
)
def test_secret_paths_in_commands_are_never_speculated(tool: str, cmd: str) -> None:
    """The verdict used to be dropped when the class matched the registry's (CORRECTIONS 69)."""
    cfg = EffectsConfig(mode=Mode.ON)
    args = {"command": cmd}
    c = Classifier(cfg).mcp(ServerRef(BUILTIN_SERVER, BUILTIN_PACKAGE), tool, args)
    assert c.shell is not None
    d = Policy(cfg).decide(c, args)
    assert not d.speculate
    assert "secret path" in d.reason


def test_shell_verdict_fields() -> None:
    v = classify_shell("cat a.txt | grep -n x *.md")
    assert v.commands == (("cat", "a.txt"), ("grep", "-n", "x", "*.md"))
    assert v.globbed == ("*.md",)
    assert "a.txt" in v.words
    assert lex("a 'b c'") == [lex("a")[0], lex("'b c'")[0]]


def test_classify_argv() -> None:
    assert classify_argv(["bash", "-lc", "git status"]).effect is E0
    assert classify_argv(["git", "status"]).effect is E0
    assert classify_argv(["ls", "a; rm -rf x"]).effect is E0  # one quoted operand
    assert classify_argv(["rm", "-rf", "x"]).effect is U
    assert classify_argv(["bash", "-c", "rm x"]).effect is U


# --------------------------------------------------------------------------
# MCP annotations
# --------------------------------------------------------------------------


def test_prd_annotation_example() -> None:
    ann = {"readOnlyHint": True, "openWorldHint": True}
    assert trusted_class(ann) is E3
    assert hint_floor(ann) is E3


def test_trusted_class_uses_spec_defaults() -> None:
    assert trusted_class(None) is U
    assert trusted_class({}) is U
    assert trusted_class({"readOnlyHint": True}) is E3  # openWorldHint defaults to true
    assert trusted_class({"readOnlyHint": True, "openWorldHint": False}) is E0
    assert trusted_class({"readOnlyHint": False, "openWorldHint": False}) is E4
    assert trusted_class({"title": "x", "destructiveHint": False}) is E5
    assert trusted_class({"readOnlyHint": True, "destructiveHint": True}) is U
    assert trusted_class({"readOnlyHint": "yes"}) is U


def test_hint_floor_reads_present_hints_only() -> None:
    assert hint_floor(None) is E0
    assert hint_floor({"title": "x"}) is E0
    assert hint_floor({"readOnlyHint": False}) is E4
    assert hint_floor({"readOnlyHint": False, "openWorldHint": True}) is E5
    assert hint_floor({"destructiveHint": True}) is E4
    assert hint_floor({"openWorldHint": True}, base=E2) is E0  # E2 stays E2
    assert hint_floor({"openWorldHint": True}) is E3
    assert hint_floor({"readOnlyHint": True, "destructiveHint": True}) is U
    assert hint_floor({"openWorldHint": 1}) is U


annotation_dicts = st.dictionaries(
    st.sampled_from(["readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint", "x"]),
    st.one_of(st.booleans(), st.none(), st.integers(0, 1), st.text(max_size=3)),
)


@given(st.sampled_from(sorted(e.key for e in Classifier().registry.entries() if e.effect)),
       annotation_dicts)  # fmt: skip
def test_annotations_never_loosen_a_registry_class(key: str, ann: dict[str, object]) -> None:
    c = Classifier()
    group, tool = key.split(":", 1)
    if group not in c.registry.servers:
        return
    srv = c.registry.servers[group]
    base = srv.tools[tool].effect
    assert base is not None
    got = c.mcp(ServerRef("s", srv.packages[0]), tool, {}, ann).effect
    assert leq(base, got)


def test_trust_annotations_config() -> None:
    cfg = EffectsConfig(trust_annotations=frozenset({"mine"}))
    c = Classifier(cfg)
    closed = {"readOnlyHint": True, "openWorldHint": False}
    assert c.mcp(ServerRef("mine"), "t", {}, closed).effect is E0
    assert c.mcp(ServerRef("other"), "t", {}, closed).effect is U


# --------------------------------------------------------------------------
# Taint and secrets
# --------------------------------------------------------------------------


def test_leaves() -> None:
    v = {"b": [1, {"c": "x"}], "a": None, "d": True}
    assert list(leaves(v)) == [("$.b[0]", "1"), ("$.b[1].c", "x")]


def test_taint_default_deny_and_trusted_text() -> None:
    t = TaintTracker()
    assert t.label({"owner": "acme", "issue": 42}).tainted
    t.add_trusted(Origin.USER_PROMPT, "please fix issue 42 in acme/widgets")
    assert not t.label({"owner": "acme", "repo": "widgets", "issue": 42}).tainted
    # token-bounded: "42" inside "4242" is not evidence
    assert t.label({"issue": 4}).tainted
    lab = t.label({"owner": "acme", "q": "secret-token"})
    assert lab.tainted
    assert lab.tainted_leaves == ("$.q",)
    assert not t.label({}).tainted
    with pytest.raises(ValueError, match="not a trusted origin"):
        t.add_trusted(Origin.TOOL_OUTPUT, "x")


def test_taint_propagates_through_predictor_sources() -> None:
    t = TaintTracker()
    t.add_trusted(Origin.CONFIG, "acme widgets")
    args = {"owner": "acme", "repo": "widgets"}
    assert not t.label(args, ["repeat"]).tainted
    assert not t.label(args, ["edited"]).tainted
    assert t.label(args, ["mention"]).tainted  # taken from a tool output
    assert t.label(args, ["popular"]).tainted  # from the training corpus
    assert t.label(args, ["never-heard-of"]).tainted
    t.add_output("acme widgets")  # outputs never make anything trusted
    assert t.outputs_seen == 1


def test_taint_whole_url_rule() -> None:
    # F3 (ADR 0031): a URL value must equal a whole URL of trusted text.
    url = "https://docs.example.com/v2/guide/intro.html"
    t = TaintTracker()
    t.add_trusted(Origin.USER_PROMPT, f"The guide ({url}) says so. See also {url}.")
    t.add_trusted(Origin.CONFIG, "mirror: https://mirror.example.com/a")
    assert t.origin_of(url) is Origin.USER_PROMPT
    assert t.origin_of("https://mirror.example.com/a") is Origin.CONFIG
    for fragment in (
        "https://docs.example.com/v2/guide",  # boundary prefix: trusted before F3
        "https://docs.example.com",
        url + "?q=1",
        url + "#top",
        "https://docs.example.com/v2/guide/intro",
    ):
        assert t.origin_of(fragment) is Origin.UNKNOWN, fragment
    # Non-URL values keep the token-span rule.
    assert t.origin_of("docs.example.com") is Origin.USER_PROMPT
    assert t.origin_of("guide") is Origin.USER_PROMPT
    assert t.label({"url": url}).origins == frozenset({Origin.USER_PROMPT})
    assert t.label({"url": "https://docs.example.com/v2"}).tainted


def test_urls_in_and_looks_like_url() -> None:
    assert urls_in("see https://a.b/c, and (ftp://x/y).") == {"https://a.b/c", "ftp://x/y"}
    assert looks_like_url("https://a.b/c")
    assert not looks_like_url("curl https://a.b/c")
    assert not looks_like_url("a.b/c")


_url_part = st.text(alphabet="abcdefghij0123456789-", min_size=1, max_size=6)


@given(
    host=_url_part,
    segs=st.lists(_url_part, min_size=1, max_size=5),
    cut=st.integers(min_value=1, max_value=60),
)
def test_taint_no_proper_prefix_of_a_trusted_url_is_trusted(
    host: str, segs: list[str], cut: int
) -> None:
    url = f"https://{host}.example/" + "/".join(segs)
    t = TaintTracker()
    t.add_trusted(Origin.USER_PROMPT, f"read {url} please")
    prefix = url[: max(len("https://x"), len(url) - cut)]
    assert t.origin_of(url) is Origin.USER_PROMPT
    if prefix != url and looks_like_url(prefix):
        assert t.origin_of(prefix) is Origin.UNKNOWN


@pytest.mark.parametrize(
    ("path", "secret"),
    [
        (".env", True),
        ("app/.env.production", True),
        ("certs/server.pem", True),
        ("id_rsa", True),
        ("~/.ssh/config", True),
        ("/home/u/.aws/config", True),
        ("aws_credentials.json", True),
        ("CREDENTIALS", True),
        ("src/main.py", False),
        ("docs/environment.md", False),
        ("", False),
    ],
)
def test_secret_paths(path: str, secret: bool) -> None:
    assert is_secret_path(path) is secret


def test_secret_in_words_and_globs() -> None:
    assert secret_in(["cat", "--file=.env"]) == "--file=.env"
    assert secret_in(["ls", "src"]) is None
    assert secret_in([], ["*.pem"]) == "*.pem"
    assert secret_in([], [".e*"]) == ".e*"
    assert secret_in([], ["*.py"]) is None


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


def test_config_defaults_are_conservative() -> None:
    cfg = EffectsConfig()
    assert cfg.mode is Mode.SHADOW
    assert not cfg.allow_hosts
    assert not cfg.overrides
    assert not cfg.trust_annotations
    assert cfg.budgets == Budgets(2, 30.0, 2 * 1024**3)


def test_load_config_project_overrides_global(tmp_path: Path) -> None:
    g = tmp_path / "config.toml"
    g.write_text(
        'mode = "on"\n[effects]\nallow_hosts = ["API.github.com"]\n'
        '[effects.overrides]\n"mcp:a:b" = "E0"\n[budgets]\nmax_concurrent = 4\n'
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".lookahead.toml").write_text(
        'mode = "shadow"\n[effects.servers]\ngh = "github-mcp-server"\n'
        "[budgets]\nsandbox_disk_gb = 0.5\n"
    )
    cfg = load_config(g, proj)
    assert cfg.mode is Mode.SHADOW
    assert cfg.allow_hosts == {"api.github.com"}
    assert cfg.overrides == {"mcp:a:b": E0}
    assert cfg.servers == {"gh": "github-mcp-server"}
    assert cfg.budgets.max_concurrent == 4
    assert cfg.budgets.sandbox_disk_bytes == 512 * 1024**2
    assert len(cfg.sources) == 2
    assert load_config(tmp_path / "missing.toml").sources == ()


# --------------------------------------------------------------------------
# Policy
# --------------------------------------------------------------------------


def _cls(effect: Effect, hosts: tuple[str, ...] = ()) -> Classification:
    return Classification(effect, "registry", "test", "k", hosts)


def test_policy_per_class() -> None:
    p = Policy(EffectsConfig(mode=Mode.ON))
    assert p.decide(_cls(E0), {"file_path": "src/a.py"}).speculate
    d = p.decide(_cls(E1), {})
    assert d.speculate
    assert d.serve
    assert d.requirement is Requirement.SANDBOX
    for e in (E3, E4, E5, U):
        d = p.decide(_cls(e))
        assert not d.speculate
        assert "never" in d.reason


def test_policy_modes() -> None:
    assert not Policy(EffectsConfig(mode=Mode.OFF)).decide(_cls(E0)).speculate
    d = Policy(EffectsConfig(mode=Mode.SHADOW)).decide(_cls(E0))
    assert d.speculate
    assert not d.serve
    assert Policy().config.mode is Mode.SHADOW


def test_policy_secret_paths() -> None:
    p = Policy()
    assert "secret" in p.decide(_cls(E0), {"file_path": "x/.env"}).reason
    sh = Classifier().builtin("claude-code", "Bash", {"command": "cat id_rsa"})
    assert sh.effect is E0
    assert not p.decide(sh).speculate
    sh = Classifier().builtin("claude-code", "Bash", {"command": "cat *.pem"})
    assert not p.decide(sh).speculate
    ok = Classifier().builtin("claude-code", "Bash", {"command": "cat *.py"})
    assert p.decide(ok).speculate


def test_policy_e1_not_on_windows() -> None:
    assert not Policy(platform="win32").decide(_cls(E1)).speculate
    assert Policy(platform="linux").decide(_cls(E1)).speculate


def test_policy_e2_needs_allowlist_and_untainted_args() -> None:
    gh = _cls(E2, ("api.github.com",))
    args = {"owner": "acme", "repo": "widgets", "issue_number": 7}
    assert "not allowlisted" in Policy().decide(gh, args).reason
    cfg = EffectsConfig(allow_hosts=frozenset({"api.github.com"}))
    t = TaintTracker()
    p = Policy(cfg, t)
    assert "tainted" in p.decide(gh, args).reason
    t.add_trusted(Origin.USER_PROMPT, "look at acme/widgets issue 7")
    assert p.decide(gh, args).speculate
    assert not p.decide(gh, args, sources=["mention"]).speculate
    assert "no known host" in p.decide(_cls(E2), args).reason


def test_budgets() -> None:
    clock = VirtualClock()
    m = BudgetMeter(
        Budgets(max_concurrent=2, cpu_seconds_per_minute=30, sandbox_disk_bytes=100), clock
    )
    p = Policy(meter=m)
    m.start()
    m.start()
    assert "running" in p.decide(_cls(E0)).reason
    m.finish(20)
    m.finish(15)
    assert m.cpu_last_minute() == 35
    assert "CPU" in p.decide(_cls(E0)).reason
    clock.advance(61)
    assert m.cpu_last_minute() == 0
    assert p.decide(_cls(E0)).speculate
    m.set_disk(200)
    assert "disk" in p.decide(_cls(E1)).reason
    assert p.decide(_cls(E0)).speculate
    with pytest.raises(RuntimeError):
        BudgetMeter(Budgets(), clock).finish(1)
