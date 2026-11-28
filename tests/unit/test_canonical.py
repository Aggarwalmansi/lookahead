from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.ltf.canonical import (
    EXTERNAL_PREFIX,
    args_key,
    canonical_json,
    canonical_path,
    canonical_shell,
    make_repo_id,
    make_session_id,
    shell_tokens,
    split_simple_commands,
)

ROOT = "/home/u/repo"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/a.py", "src/a.py"),
        ("./src/./a.py", "src/a.py"),
        ("src/../lib/b.py", "lib/b.py"),
        ("src\\win\\c.py", "src/win/c.py"),
        ("/home/u/repo/src/a.py", "src/a.py"),
        ("/home/u/repo", "."),
        ("/home/u/repo/", "."),
        ("", "."),
        ("/home/u/repo/./x/../y", "y"),
    ],
)
def test_canonical_path_inside_repo(path: str, expected: str) -> None:
    assert canonical_path(path, ROOT) == expected


def test_canonical_path_external_is_hashed() -> None:
    a = canonical_path("/etc/passwd", ROOT)
    b = canonical_path("/var/passwd", ROOT)
    assert a.startswith(EXTERNAL_PREFIX)
    assert "passwd" not in a
    assert a != b  # same basename, different files: must not collide
    assert canonical_path("/home/u/repo2/a.py", ROOT).startswith(EXTERNAL_PREFIX)


def test_canonical_path_escaping_relative() -> None:
    assert canonical_path("../other/x.py", ROOT).startswith(EXTERNAL_PREFIX)
    assert canonical_path("../repo/x.py", ROOT) == "x.py"
    assert canonical_path("../x", None).startswith(EXTERNAL_PREFIX)
    assert canonical_path("/abs/x", None).startswith(EXTERNAL_PREFIX)
    assert canonical_path("a/./b", None) == "a/b"


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("  pytest   -x  tests/  ", "pytest -x tests/"),
        ("pytest\t-q", "pytest -q"),
        ("echo 'a   b'", "echo 'a   b'"),
        ('echo "a   b"  c', 'echo "a   b" c'),
        ("a  \n\n  b", "a\nb"),
        ("a \\\n  b", "a b"),
        ("echo a\\ \\ b", "echo a\\ \\ b"),
        ('echo "x \\"  y"', 'echo "x \\"  y"'),
        ("cat <<EOF\n  keep   spaces\nEOF\n", "cat <<EOF\n  keep   spaces\nEOF"),
    ],
)
def test_canonical_shell(cmd: str, expected: str) -> None:
    assert canonical_shell(cmd) == expected


def test_canonical_shell_does_not_merge_distinct_commands() -> None:
    assert canonical_shell("echo $HOME") != canonical_shell("echo '$HOME'")
    assert canonical_shell("a\nb") != canonical_shell("a b")


@given(st.text(max_size=60))
def test_canonical_shell_idempotent(cmd: str) -> None:
    once = canonical_shell(cmd)
    assert canonical_shell(once) == once


def test_shell_tokens_and_split() -> None:
    toks = shell_tokens("cd x && pytest -q | tee out; echo done")
    assert toks is not None
    assert split_simple_commands(toks) == [
        ["cd", "x"],
        ["pytest", "-q"],
        ["tee", "out"],
        ["echo", "done"],
    ]
    assert shell_tokens("echo 'unterminated") is None


def test_canonical_json_sorts_drops_and_normalises() -> None:
    args = {
        "z": 1,
        "command": "  ls   -la ",
        "request_id": "r-1",
        "file_path": "/home/u/repo/./a.py",
        "nested": {"b": 2, "a": [{"traceId": "t", "k": "v"}]},
        "description": "keep by default",
    }
    out = canonical_json(args, ROOT)
    assert out == {
        "command": "ls -la",
        "description": "keep by default",
        "file_path": "a.py",
        "nested": {"a": [{"k": "v"}], "b": 2},
        "z": 1,
    }
    assert isinstance(out, dict)
    assert list(out) == sorted(out)
    dropped = canonical_json(args, ROOT, extra_volatile=frozenset({"description"}))
    assert isinstance(dropped, dict)
    assert "description" not in dropped


def test_line_ranges_are_kept() -> None:
    a = canonical_json({"file_path": "a.py", "offset": 1, "limit": 10}, ROOT)
    b = canonical_json({"file_path": "a.py", "offset": 11, "limit": 10}, ROOT)
    assert args_key("read_file", a) != args_key("read_file", b)


def test_args_key_properties() -> None:
    k = args_key("read_file", {"file_path": "a.py"})
    assert len(k) == 64
    assert k == args_key("read_file", {"file_path": "a.py"})
    assert k != args_key("list_dir", {"file_path": "a.py"})
    # Key order in input does not matter after canonicalisation.
    x = canonical_json({"a": 1, "b": 2})
    y = canonical_json({"b": 2, "a": 1})
    assert args_key("t", x) == args_key("t", y)


def test_ids_are_stable() -> None:
    assert make_session_id("/p/s.jsonl", "abc") == make_session_id("/p/s.jsonl", "abc")
    assert make_session_id("/p/s.jsonl", "abc") != make_session_id("/p/s.jsonl", "abd")
    rid = make_repo_id("/home/u/repo")
    assert rid.startswith("repo_")
    assert "home" not in rid
