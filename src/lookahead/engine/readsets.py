"""What a call reads and writes, for coherence (PRD 7.3).

``read_spec`` gives the read-set of a speculable call, or ``None`` if it
cannot be bounded, and then the call is not speculated. ``write_paths``
gives the write-set of a fencing call, or ``None`` for "unknown", which
means a full flush.

* Built-in ``read_file`` / ``list_dir`` read one file or listing.
* ``search_text``, git reads and E0 shell commands read a tree, and are
  stamped by an in-place tree snapshot.
* ``run_tests`` (E1) is stamped by the repo's content root, because it
  runs on a sandbox copy.
* ``run_command`` (the reference agent's bash) reads the whole tree at E0
  and the content root at E1. A command naming the repo by absolute path
  is not speculated: it would reach outside the sandbox.
* Registry file tools (Claude Code ``Read``, MCP filesystem reads) read the
  paths in their path arguments.

Paths outside the repo root are not speculated.
"""

from __future__ import annotations

import posixpath
from typing import Any

from lookahead.effects.classify import Classification
from lookahead.engine.coherence import DEFAULT_EXCLUDE, ReadSpec
from lookahead.engine.types import BUILTIN_SERVER, ToolCall
from lookahead.ltf.schema import Effect

PATH_ARGS = ("path", "file_path", "notebook_path", "source", "destination")
MULTI_PATH_ARGS = ("paths",)
TREE_TOOLS = frozenset({"search_text", "git_status", "git_diff", "git_log"})
GIT_TOOLS = frozenset({"git_status", "git_diff", "git_log"})
COMMAND_TOOLS = frozenset({"run_command", "run_tests"})
#: Directories whose contents E1 sandboxes do not copy (see engine.sandbox).
SANDBOX_EXCLUDE: frozenset[str] = frozenset({".git"})


def rel(path: Any, root: str) -> str | None:
    """Repo-relative POSIX path, or ``None`` if outside the root or not a path."""
    if not isinstance(path, str) or not path or "\0" in path:
        return None
    p = path.replace("\\", "/")
    if posixpath.isabs(p):
        r = root.rstrip("/")
        if p == r:
            return ""
        if not p.startswith(r + "/"):
            return None
        p = p[len(r) + 1 :]
    p = posixpath.normpath(p)
    if p == ".":
        return ""
    if p == ".." or p.startswith("../"):
        return None
    return p


def _paths(args: dict[str, Any], root: str) -> list[str] | None:
    out: list[str] = []
    for k in PATH_ARGS:
        if k in args:
            r = rel(args[k], root)
            if r is None:
                return None
            out.append(r)
    for k in MULTI_PATH_ARGS:
        v = args.get(k)
        if isinstance(v, list):
            for x in v:
                r = rel(x, root)
                if r is None:
                    return None
                out.append(r)
    return out


def read_spec(
    call: ToolCall,
    c: Classification,
    root: str,
    tree_exclude: frozenset[str] = DEFAULT_EXCLUDE,
    sandbox_links: tuple[str, ...] = (),
) -> ReadSpec | None:
    """``tree_exclude``: paths tree stamps skip (git's object store plus the
    directories git ignores). ``sandbox_links``: listings that stand in for
    the directories E1 sandboxes symlink rather than copy
    (``sandbox.link_stamp_dirs``)."""
    if (
        call.server == BUILTIN_SERVER
        and call.tool in COMMAND_TOOLS
        and root
        and root.rstrip("/") in str(call.args.get("command") or "")
    ):
        return None  # an absolute repo path would escape the sandbox / tree stamp
    if c.effect is Effect.HERMETIC_COMPUTE:
        return ReadSpec(content="", dirs=tuple(sandbox_links))
    if c.effect is Effect.NET_READ_TRUSTED:
        return ReadSpec()  # remote state: valid only within the E2 TTL (engine.buffer)
    if c.effect is not Effect.LOCAL_READ:
        return None
    args = call.args
    if call.server == BUILTIN_SERVER:
        if call.tool == "read_file":
            r = rel(args.get("path"), root)
            return ReadSpec(files=(r,)) if r else None
        if call.tool == "list_dir":
            r = rel(args.get("path", "."), root)
            return ReadSpec(dirs=(r,)) if r is not None else None
        if call.tool == "run_command":  # an E0 shell command: may read anything, ignored files too
            return ReadSpec(trees=("",), exclude=DEFAULT_EXCLUDE)
        if call.tool in GIT_TOOLS:
            return ReadSpec(trees=("",), exclude=tree_exclude)
        if call.tool in TREE_TOOLS:
            r = rel(args.get("path", "."), root)
            return ReadSpec(trees=(r,), exclude=tree_exclude) if r is not None else None
        return None
    if c.shell is not None:
        return ReadSpec(trees=("",), exclude=DEFAULT_EXCLUDE)  # a shell may read ignored files
    paths = _paths(args, root)
    if not paths:
        return None
    return ReadSpec(files=tuple(paths))


def write_paths(call: ToolCall, c: Classification, root: str) -> list[str] | None:
    """Paths a fencing call may change; ``None`` = unknown (flush everything)."""
    if c.effect is not Effect.LOCAL_WRITE or c.shell is not None:
        return None
    paths = _paths(call.args, root)
    return paths or None
