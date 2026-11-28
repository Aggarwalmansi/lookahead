"""Canonicalisation of tool arguments (PRD Section 4).

Two tool calls are "the same call" exactly when their ``args_key`` is equal.
Every function here is pure: no filesystem access, no clock, no randomness.

Rules:

* Paths are made relative to the repo root, separators normalised, ``.`` and
  ``..`` collapsed. Absolute paths outside the repo become
  ``<external>/<hash>`` (hash of the full normalised path, so two different
  external files never collide; see docs/CORRECTIONS.md).
* JSON args: keys sorted, known-volatile fields dropped, whitespace in shell
  commands normalised. Canonicalisation must never make two calls with
  different results share a key, so it errs towards keeping fields: generic
  ``timestamp``-like fields are kept, and label-only fields (e.g. Claude Code's
  Bash ``description``) are dropped only for the tools that declare them via
  ``extra_volatile``.
* Line ranges in reads (``offset``/``limit`` etc.) are kept: they change the
  result.
* Content-bearing fields (file bodies, edit strings: :data:`CONTENT_FIELDS`)
  become ``{"sha256": ..., "bytes": ...}`` so LTF never stores file contents
  (ADR 0002) while equal contents still give equal keys.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import shlex
import uuid
from collections.abc import Iterable, Mapping

from pydantic import JsonValue

EXTERNAL_PREFIX = "<external>/"

#: Argument fields that never change a tool's result and vary call to call.
VOLATILE_FIELDS: frozenset[str] = frozenset(
    {
        "request_id",
        "requestId",
        "nonce",
        "trace_id",
        "traceId",
        "span_id",
        "spanId",
        "idempotency_key",
        "_meta",
    }
)

#: Argument fields that hold a shell command string.
SHELL_FIELDS: frozenset[str] = frozenset({"command", "cmd"})

#: Argument fields that hold a filesystem path.
PATH_FIELDS: frozenset[str] = frozenset(
    {
        "file_path",
        "filePath",
        "path",
        "notebook_path",
        "filename",
        "dir",
        "directory",
        "cwd",
        "workdir",
    }
)

#: Argument fields that hold file contents, edit text or model prose
#: (OpenHands ``think`` / ``finish``). Replaced by a digest.
CONTENT_FIELDS: frozenset[str] = frozenset(
    {
        "content",
        "file_text",
        "old_string",
        "new_string",
        "oldString",
        "newString",
        "old_str",
        "new_str",
        "new_source",
        "patch",
        "patchText",
        "body",
        "thought",
        "message",
    }
)

#: Namespace for :func:`make_session_id` (uuid5). Fixed forever.
_SESSION_NS = uuid.UUID("6f1c2a52-1d0e-4b7e-9a51-6c0d4f3b8e21")


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def short_hash(data: str | bytes, n: int = 16) -> str:
    return sha256_hex(data)[:n]


def make_session_id(source_path: str, source_id: str) -> str:
    """Stable session id across re-ingest: uuid5 of source path + source id."""
    return str(uuid.uuid5(_SESSION_NS, f"{source_path}\x00{source_id}"))


def make_repo_id(identity: str) -> str:
    """Hashed repo identity (e.g. of a remote URL or project path)."""
    return "repo_" + short_hash(identity)


def _norm_posix(p: str) -> str:
    p = p.replace("\\", "/")
    if p == "":
        return "."
    return posixpath.normpath(p)


def canonical_path(path: str, repo_root: str | None) -> str:
    """Canonicalise ``path`` relative to ``repo_root``.

    Relative paths are interpreted relative to the repo root. If ``repo_root``
    is ``None``, absolute paths are treated as external and relative paths are
    only normalised.
    """
    p = _norm_posix(path)
    root = _norm_posix(repo_root) if repo_root else None
    if posixpath.isabs(p):
        if root is not None and posixpath.isabs(root):
            if p == root:
                return "."
            if p.startswith(root.rstrip("/") + "/"):
                return posixpath.relpath(p, root)
        return EXTERNAL_PREFIX + short_hash(p)
    # Relative: must not escape the repo root.
    if p == ".." or p.startswith("../"):
        if root is not None and posixpath.isabs(root):
            return canonical_path(posixpath.join(root, p), root)
        return EXTERNAL_PREFIX + short_hash(p)
    return p


def canonical_shell(cmd: str) -> str:
    """Normalise whitespace in a shell command without changing its meaning.

    Runs of unquoted spaces/tabs collapse to one space; runs of unquoted
    whitespace containing a newline collapse to a single newline (newline is a
    command separator); backslash-newline continuations become a space;
    leading/trailing whitespace is stripped. Text inside quotes is untouched.
    Commands containing a here-document (``<<``) are only stripped, since the
    body's whitespace is data.
    """
    if "<<" in cmd:
        return cmd.strip()
    out: list[str] = []
    pending_ws: str | None = None  # None, " " or "\n"
    quote: str | None = None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is None:
            if ch == "\\" and i + 1 < n and cmd[i + 1] == "\n":
                pending_ws = pending_ws or " "
                i += 2
                continue
            if ch in " \t\n\r":
                if ch == "\n":
                    pending_ws = "\n"
                elif pending_ws is None:
                    pending_ws = " "
                i += 1
                continue
            if pending_ws is not None:
                if out:
                    out.append(pending_ws)
                pending_ws = None
            if ch == "\\" and i + 1 < n:
                out.append(cmd[i : i + 2])
                i += 2
                continue
            if ch in "'\"":
                quote = ch
            out.append(ch)
        else:
            if quote == '"' and ch == "\\" and i + 1 < n:
                out.append(cmd[i : i + 2])
                i += 2
                continue
            if ch == quote:
                quote = None
            out.append(ch)
        i += 1
    return "".join(out)


#: Shell control operators that separate simple commands.
CONTROL_OPERATORS: frozenset[str] = frozenset({"&&", "||", ";", "|", "&", "|&", "(", ")", ";;"})


def shell_tokens(cmd: str) -> list[str] | None:
    """Tokenise a shell command, keeping operators as separate tokens.

    Returns ``None`` if the command cannot be tokenised.
    """
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        return None


def split_simple_commands(tokens: Iterable[str]) -> list[list[str]]:
    """Split a token list on control operators into simple commands."""
    cmds: list[list[str]] = [[]]
    for tok in tokens:
        if tok in CONTROL_OPERATORS:
            if cmds[-1]:
                cmds.append([])
        else:
            cmds[-1].append(tok)
    return [c for c in cmds if c]


def content_digest(text: str) -> dict[str, JsonValue]:
    """Stand-in for content-bearing argument text: sha256 + UTF-8 size."""
    data = text.encode("utf-8")
    return {"sha256": sha256_hex(data), "bytes": len(data)}


def canonical_json(
    value: JsonValue,
    repo_root: str | None = None,
    extra_volatile: frozenset[str] = frozenset(),
) -> JsonValue:
    """Canonicalise a JSON argument object.

    ``extra_volatile`` names top-level fields to drop for this particular tool
    (label-only fields). Nested objects only drop :data:`VOLATILE_FIELDS`.
    """
    if isinstance(value, Mapping):
        out: dict[str, JsonValue] = {}
        for k in sorted(value):
            if k in VOLATILE_FIELDS or k in extra_volatile:
                continue
            v = value[k]
            if k in CONTENT_FIELDS and isinstance(v, str):
                out[k] = content_digest(v)
            elif k in SHELL_FIELDS and isinstance(v, str):
                out[k] = canonical_shell(v)
            elif k in PATH_FIELDS and isinstance(v, str):
                out[k] = canonical_path(v, repo_root)
            else:
                out[k] = canonical_json(v, repo_root)
        return out
    if isinstance(value, list):
        return [canonical_json(v, repo_root) for v in value]
    return value


def dumps_canonical(value: JsonValue) -> str:
    """Deterministic JSON encoding used for hashing."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def args_key(tool: str, args_canonical: JsonValue) -> str:
    """sha256 of canonical tool + canonical args. Equality means same call."""
    return sha256_hex(dumps_canonical({"tool": tool, "args": args_canonical}))
