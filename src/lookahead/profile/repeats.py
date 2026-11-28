"""Repeat-call and edit -> test analysis (PRD 6.3, 6.4).

**Repeat reads** are the pure dedup opportunity: a read whose ``args_key``
already appeared earlier in the session, with an ``ok`` result, and with no
intervening call that may have written to its read-set.

Invalidation is conservative (it can only under-count repeats):

* ``edit_file`` / ``write_file`` with a known path invalidate reads of that
  path, of any parent directory of it, and reads with no path (repo-wide
  search), whatever their status (a failed write may still have written).
* Calls known not to write local files (:data:`NON_WRITING`) invalidate
  nothing.
* Anything else (shell, tests, builds, git writes, MCP, subagents, other)
  invalidates every read.

**Tests after edits**: ``run_tests`` calls with at least one successful
``edit_file`` / ``write_file`` since the previous ``run_tests`` (or session
start), i.e. the edit -> test loop whose arguments are near-deterministic.
"""

from __future__ import annotations

from lookahead.ltf.canonical import PATH_FIELDS
from lookahead.ltf.schema import CanonicalTool, Session, ToolCall, ToolStatus

T = CanonicalTool

READ_TOOLS: frozenset[CanonicalTool] = frozenset(
    {T.READ_FILE, T.LIST_DIR, T.SEARCH_TEXT, T.SEARCH_FILES, T.GIT_READ}
)
NON_WRITING: frozenset[CanonicalTool] = READ_TOOLS | {T.TODO, T.WEB_FETCH, T.WEB_SEARCH, T.SUBMIT}
PATH_WRITES: frozenset[CanonicalTool] = frozenset({T.EDIT_FILE, T.WRITE_FILE})


def call_path(c: ToolCall) -> str | None:
    """The single path a call reads or writes, if its args name one."""
    args = c.args_canonical
    if not isinstance(args, dict):
        return None
    for k in sorted(PATH_FIELDS):
        v = args.get(k)
        if isinstance(v, str) and v not in {"", "."}:
            return v.rstrip("/")
    return None


def invalidates(writer: ToolCall, read_path: str | None) -> bool:
    """May ``writer`` have changed the result of a read of ``read_path``?"""
    if writer.tool in NON_WRITING:
        return False
    if writer.tool in PATH_WRITES:
        wp = call_path(writer)
        if wp is None or read_path is None:
            return True
        return wp == read_path or wp.startswith(read_path + "/")
    return True


def repeat_reads(session: Session) -> list[ToolCall]:
    """Reads that repeat an earlier valid read with the same ``args_key``."""
    valid: dict[str, str | None] = {}
    out: list[ToolCall] = []
    for c in session.tool_calls():
        if c.tool in READ_TOOLS:
            if c.args_key in valid:
                out.append(c)
            elif c.status == ToolStatus.OK:
                valid[c.args_key] = call_path(c)
            continue
        if c.tool in NON_WRITING:
            continue
        valid = {k: p for k, p in valid.items() if not invalidates(c, p)}
    return out


def runs_after_edits(session: Session) -> list[ToolCall]:
    out: list[ToolCall] = []
    edited = False
    for c in session.tool_calls():
        if c.tool in PATH_WRITES and c.status == ToolStatus.OK:
            edited = True
        elif c.tool == T.RUN_TESTS:
            if edited:
                out.append(c)
            edited = False
    return out
