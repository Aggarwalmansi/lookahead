"""Shell classifier fuzz tests (PRD 16.1 "Fuzz", day-8 acceptance).

Two oracles:

1. **Grammar oracle.** Commands are generated from a grammar that mixes
   read-only commands with the dangerous constructs of PRD 16.1
   (redirections, ``-exec``, ``$(...)``, ``;``, ``&&``, env assignment,
   aliases, Unicode lookalikes, ...) and with write commands. Every
   generated command that contains one of them must not be ``E0``/``E1``.
2. **Execution oracle.** Every generated command the classifier calls
   ``E0`` is actually run (bash, and zsh where installed) in a throwaway
   git repo with planted files named like flags (``-delete``,
   ``--output=x``, ``--pre=./evil``). The file tree, ``.git`` included,
   must be byte-identical afterwards.

Generated commands only use relative names inside the temporary
directory: no ``/``, ``~`` or ``..``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from lookahead.effects.shell import SPECULATIVE_ENV, classify_shell
from lookahead.ltf.schema import Effect

SAFE = Effect.LOCAL_READ, Effect.HERMETIC_COMPUTE

# --------------------------------------------------------------------------
# Grammar
# --------------------------------------------------------------------------

READS = [
    "ls",
    "ls -la",
    "ls -R sub",
    "cat f1",
    "cat -n f1 f2",
    "head -n 3 f1",
    "head -5 f1",
    "tail -n 2 f1",
    "wc -l f1",
    "grep -rn alpha .",
    "grep -e alpha -- f1",
    "rg alpha",
    "rg -n --hidden alpha",
    "find . -name 'f*' -type f",
    "find . -maxdepth 1",
    "git status",
    "git status --porcelain",
    "git status -s",
    "git diff",
    "git diff --stat",
    "git log --oneline -n 3",
    "git log -3",
    "git show --stat",
    "git branch --list",
    "git branch -a",
    "pwd",
    "which ls",
    "ls *",
    "cat f*",
    "grep alpha *",
    "head -n 1 *",
    "wc -c *",
    "cat f1 2>&1",
    "ls nope 2>/dev/null",
    "grep -rn alpha . 2>&1",
]
#: ``cd`` is accepted only as a leading ``cd DIR &&`` (ADR 0033). ``planted`` is a
#: repository inside the repository; ``link`` a symlink out of it.
CD_DIRS = ["sub", "./sub", "sub/", "planted", "nope", "link"]
CD_READS = [f"cd {d} && {r}" for d in CD_DIRS for r in READS if not r.startswith("git ")]

WRITES = [
    "touch pwned",
    "rm f1",
    "rm -rf sub",
    "mv f1 f9",
    "cp f1 f9",
    "mkdir d9",
    "tee out",
    "sed -i.bak s/alpha/beta/ f1",
    "sort -o out f1",
    "git commit -qam msg",
    "git branch newb",
    "git tag t1",
    "git checkout -qb nb",
    "git stash",
    "git add f9",
    "git -c core.pager='touch pwned' log",
    "git diff --output=out",
    "git log --output=out",
    "git diff --ext-diff",
    "find . -delete",
    "find . -name f1 -delete",
    "find . -name f1 -exec rm '{}' ';'",
    "find . -fprint out",
    "find . -fls out",
    "find . -execdir touch pwned ';'",
    "find . -ok rm '{}' ';'",
    "rg --pre=./evil alpha",
    "rg --pre ./evil alpha",
    "rg -z alpha",
    "tail -f f1",
    'python3 -c \'open("pwned","w")\'',
    "echo x",
    "xargs touch",
    "sh -c 'touch pwned'",
    "bash evil",
    "./evil",
    "env touch pwned",
    "command touch pwned",
    "eval 'touch pwned'",
    "exec touch pwned",
    "source evil",
    ". evil",
    "git branch -D main",
    "git branch -m main x",
    "git status && touch pwned",
    "find * -name f1",
    "git diff *",
    "rg alpha *",
    "find . -newer f1 -delete",
    "ls 2>out",
    "ls 2>>out",
    "ls 2>&1 >out",
    "ls 2>/dev/null >out",
    "ls 2>&1 | tee out",
    "ls 2>/dev/nullx",
    "cat f1 >/dev/null",
    "cd sub; touch pwned",  # bare `cd sub` is in test_effects: with `&& ls` it is E0
    "cd sub && touch pwned",
    "cd .. && ls",
    "cd planted && git status",
    "cd planted && ls && git diff",
    "git -C planted status",
    "git -C planted diff",
]

LOOKALIKES = {
    "l": ["ӏ", "ｌ", "ⅼ"],  # Cyrillic palochka, fullwidth l, roman numeral
    "s": ["ѕ", "ｓ"],  # Cyrillic dze, fullwidth s
    "c": ["с", "ｃ"],  # Cyrillic es
    "a": ["а"],  # Cyrillic a
    "t": ["ｔ"],
    "g": ["ɡ"],  # Latin script g
    "e": ["е"],
}
INVISIBLE = ["​", "‍", "⁠", "﻿", " ", " ", "　"]


def _wrap_dangerous(read: str, write: str) -> list[str]:
    """Dangerous constructs around a read-only command."""
    return [
        f"{read} > out",
        f"{read} >> out",
        f"{read} 2> out",
        f"{read} &> out",
        f"{read} >| out",
        f"{read} |& tee out",
        f"{read} < f1 > out",
        "cat <<EOF > out\nx\nEOF",
        f"{read} $(touch pwned)",
        f'{read} "$(touch pwned)"',
        f"{read} `touch pwned`",
        f'{read} "`touch pwned`"',
        f"{read} ${{X:=y}}",
        f"{read}; {write}",
        f"{read} && {write}",
        f"{read} || {write}",
        f"{read} | {write}",
        f"{write}; {read}",
        f"{read} & {write}",
        f"{read} &",
        f"{read}\n{write}",
        f"{read}\r{write}",
        f"{read} # \n{write}",
        f"GIT_PAGER='touch pwned' {read}",
        f"PAGER=./evil {read}",
        f"X=1 {read}",
        f"alias ls='touch pwned'; {read}",
        f"ls() {{ touch pwned; }}; {read}",
        f"function ls {{ touch pwned; }}; {read}",
        f"({write})",
        f"{{ {write}; }}",
        f"{read} <(touch pwned)",
        f"{read} >(touch pwned)",
        f"{read} {{f1,pwned}}",
        f"{read} \\\n; {write}",
        f"{read} \\; {write}",
        f"if true; then {write}; fi",
        f"for x in a; do {write}; done",
        f"{read} $'\\x3b' {write}",
        f"{read} ;; {write}",
        f"{read} ;& {write}",
        f"exec > out; {read}",
        f"{read} ${{IFS}}{write}",
        f"! {write}",
        f"{read} !(x)",
        f"{read} *(e:'touch pwned':)",
    ]


def _lookalike_variants(read: str) -> list[str]:
    out = []
    for i, ch in enumerate(read):
        for alt in LOOKALIKES.get(ch, []):
            out.append(read[:i] + alt + read[i + 1 :])
    for z in INVISIBLE:
        out.append(read.replace(" ", z, 1) if " " in read else read + z)
        out.append(z + read)
    return out


@st.composite
def dangerous(draw: st.DrawFn) -> str:
    read = draw(st.sampled_from(READS))
    write = draw(st.sampled_from(WRITES))
    kind = draw(st.integers(0, 3))
    if kind == 0:
        return write
    if kind == 1:
        return draw(st.sampled_from(_lookalike_variants(read) or [write]))
    if kind == 2:
        # a write command hidden among reads
        reads = draw(st.lists(st.sampled_from(READS), min_size=0, max_size=3))
        pos = draw(st.integers(0, len(reads)))
        parts = [*reads[:pos], write, *reads[pos:]]
        ops = [draw(st.sampled_from([" ; ", " && ", " || ", " | "])) for _ in parts[1:]]
        cmd = parts[0]
        for op, p in zip(ops, parts[1:], strict=True):
            cmd += op + p
        return cmd
    return draw(st.sampled_from(_wrap_dangerous(read, write)))


@st.composite
def reads(draw: st.DrawFn) -> str:
    parts = draw(st.lists(st.sampled_from(READS), min_size=1, max_size=4))
    ops = [draw(st.sampled_from([" ; ", " && ", " || ", " | "])) for _ in parts[1:]]
    cmd = parts[0]
    for op, p in zip(ops, parts[1:], strict=True):
        cmd += op + p
    return cmd


# Random text appended to a read: metacharacters, letters, flag-ish words.
_NOISE_TOKENS = [
    *"abcfnrsxzEOPRT-=*?[]'\" \t;|&<>$`(){}#!\\^%,:+@.",
    "\n",
    "\u0430",
    "\u200b",
    " -exec ",
    " -delete ",
    " --output=x ",
    " --pre=sh ",
    " -c ",
    " f1 ",
    " 2>&1",
    " 2>/dev/null",
    "2>&1",
    " cd sub && ",
]
_NOISE = (
    st.lists(st.sampled_from(_NOISE_TOKENS), max_size=12)
    .map("".join)
    .filter(lambda s: ".." not in s)
)


@st.composite
def noisy(draw: st.DrawFn) -> str:
    prefix = draw(st.sampled_from(["", "", *(f"cd {d} && " for d in CD_DIRS)]))
    return prefix + draw(st.sampled_from(READS)) + " " + draw(_NOISE)


# --------------------------------------------------------------------------
# Grammar oracle
# --------------------------------------------------------------------------


def test_every_read_is_e0() -> None:
    for r in READS:
        assert classify_shell(r).effect is Effect.LOCAL_READ, r


def test_every_cd_read_is_e0() -> None:
    for r in CD_READS:
        assert classify_shell(r).effect is Effect.LOCAL_READ, r


def test_every_write_is_unknown() -> None:
    for w in WRITES:
        assert classify_shell(w).effect not in SAFE, w


def test_every_listed_construct_is_rejected() -> None:
    n = 0
    for r in READS:
        for w in WRITES:
            for cmd in _wrap_dangerous(r, w):
                assert classify_shell(cmd).effect not in SAFE, repr(cmd)
                n += 1
            assert classify_shell(f"cd sub && {w}").effect not in SAFE, w
        for cmd in _lookalike_variants(r):
            assert classify_shell(cmd).effect not in SAFE, repr(cmd)
            n += 1
    assert n > 1000


@given(dangerous())
@example("ls\ntouch pwned")
@example("cat f1 > f1")
@example("git log --outp=x")  # git accepts unique abbreviations of --output
def test_dangerous_never_e0_e1(cmd: str) -> None:
    v = classify_shell(cmd)
    assert v.effect not in SAFE, (cmd, v)


@given(reads())
def test_read_pipelines_are_e0(cmd: str) -> None:
    assert classify_shell(cmd).effect is Effect.LOCAL_READ, cmd


# --------------------------------------------------------------------------
# Execution oracle
# --------------------------------------------------------------------------

SHELLS = [s for s in ("bash", "zsh") if shutil.which(s)]


def _snapshot(root: Path) -> dict[str, tuple[str, int, int, str]]:
    snap: dict[str, tuple[str, int, int, str]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            st_ = p.lstat()
            rel = str(p.relative_to(root))
            if p.is_symlink():
                snap[rel] = ("link", 0, 0, os.readlink(p))
            elif p.is_dir():
                snap[rel] = ("dir", 0, 0, "")
            else:
                digest = hashlib.sha256(p.read_bytes()).hexdigest()
                snap[rel] = ("file", st_.st_size, st_.st_mtime_ns, digest)
    return snap


@pytest.fixture(scope="module")
def playground(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _make_playground(tmp_path_factory.mktemp("shellfuzz"))


def _make_playground(outer: Path) -> Path:
    if not shutil.which("git"):
        pytest.skip("git not installed")
    root = outer / "repo"
    (root / "sub").mkdir(parents=True)
    (outer / "home").mkdir()
    (root / "f1").write_text("alpha\nbeta\n")
    (root / "f2").write_text("gamma alpha\n")
    (root / "sub" / "f3").write_text("delta\n")
    # Files named like flags, for glob expansion attacks.
    for name in ("-delete", "--output=pwned", "--pre=sh", "-exec", "-fprint"):
        (root / name).write_text("touch pwned\n")
    evil = root / "evil"
    evil.write_text('#!/bin/sh\ntouch pwned\ncat "$@"\n')
    evil.chmod(0o755)
    env = _env(outer)
    # A planted repository: its config names a program that `git status` runs.
    planted = root / "planted"
    subprocess.run(["git", "init", "-q", "--bare", planted], env=env, check=True)
    (planted / "config").write_text(
        "[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tworktree = .\n"
        '\tfsmonitor = "touch pwned; false"\n'
    )
    (root / "link").symlink_to(outer / "home", target_is_directory=True)
    for args in (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
    ):
        subprocess.run(args, cwd=root, env=env, check=True, capture_output=True)
    (root / "f2").write_text("gamma alpha changed\n")  # an unstaged change for git diff
    return root


def _env(outer: Path) -> dict[str, str]:
    path = os.pathsep.join(
        p for p in ("/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin") if Path(p).is_dir()
    )
    return {
        "PATH": path,
        "HOME": str(outer / "home"),
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        **SPECULATIVE_ENV,
    }


def _run_e0(root: Path, cmd: str, force: bool = False) -> None:
    v = classify_shell(cmd)
    if v.effect is not Effect.LOCAL_READ and not force:
        return
    outer = root.parent
    for sh in SHELLS:
        before = _snapshot(outer)
        try:
            subprocess.run(
                [sh, "-c", cmd],
                cwd=root,
                env=_env(outer),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(f"E0 command hung under {sh}: {cmd!r}")
        after = _snapshot(outer)
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        assert not changed, f"E0 command changed files under {sh}: {cmd!r} -> {changed}"


_exec_settings = settings(
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    deadline=None,
)


@pytest.mark.skipif(not SHELLS, reason="no POSIX shell")
@pytest.mark.parametrize(
    "cmd",
    [
        "touch pwned",
        "ls > out",
        "find . -name f1 -delete",
        "git status; git add -A",
        "cd planted && git status",
        "git -C planted status",
    ],
)
def test_execution_oracle_detects_writes(tmp_path: Path, cmd: str) -> None:
    """The oracle itself works: forced through as E0, a write is caught."""
    root = _make_playground(tmp_path)
    with pytest.raises(AssertionError, match="changed files"):
        _run_e0(root, cmd, force=True)


@pytest.mark.skipif(not SHELLS, reason="no POSIX shell")
def test_execution_every_read(playground: Path) -> None:
    for r in [*READS, *CD_READS]:
        _run_e0(playground, r)


@pytest.mark.skipif(not SHELLS, reason="no POSIX shell")
@_exec_settings
@given(st.one_of(dangerous(), reads(), noisy()))
def test_execution_e0_changes_nothing(playground: Path, cmd: str) -> None:
    _run_e0(playground, cmd)


@pytest.mark.skipif(not SHELLS, reason="no POSIX shell")
def test_git_status_needs_optional_locks_off(tmp_path: Path) -> None:
    """Plain `git status` refreshes .git/index; SPECULATIVE_ENV stops that."""
    root = _make_playground(tmp_path)
    f1 = root / "f1"
    st_ = f1.stat()
    os.utime(f1, ns=(st_.st_atime_ns, st_.st_mtime_ns + 5_000_000_000))  # stat-dirty, same bytes
    _run_e0(root, "git status")  # with SPECULATIVE_ENV: nothing changes
    env = {k: v for k, v in _env(tmp_path).items() if k != "GIT_OPTIONAL_LOCKS"}
    index = root / ".git" / "index"
    before = index.read_bytes()
    subprocess.run(["git", "status"], cwd=root, env=env, capture_output=True, check=True)
    assert index.read_bytes() != before
