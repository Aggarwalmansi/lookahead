"""Calls and results as the engine sees them."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Protocol

from lookahead.ltf.canonical import args_key, canonical_json

#: Server name of Lookahead's own built-in tools (PRD 10.3).
BUILTIN_SERVER = "lookahead"
BUILTIN_PACKAGE = "lookahead-agent"

#: Canonical tool (``ltf`` vocabulary) of each built-in.
BUILTIN_CANONICAL: dict[str, str] = {
    "read_file": "read_file",
    "list_dir": "list_dir",
    "search_text": "search_text",
    "git_status": "git_read",
    "git_diff": "git_read",
    "git_log": "git_read",
    "run_tests": "run_tests",
    "run_command": "other",  # resolved from the command (``ltf.vocab.classify_shell``)
}


def call_key(server: str, tool: str, args: Any) -> str:
    return args_key(f"{server}/{tool}", canonical_json(args))


@dataclass(frozen=True)
class ToolCall:
    server: str  # MCP server name, or "lookahead" for built-ins
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    package: str | None = None  # package identity of the server, when known
    _key: str = field(default="", init=False, repr=False, compare=False)

    @property
    def key(self) -> str:
        if not self._key:
            object.__setattr__(self, "_key", call_key(self.server, self.tool, self.args))
        return self._key

    @property
    def upstream(self) -> str:
        return "local" if self.server == BUILTIN_SERVER else self.server


def digest(data: bytes | str) -> str:
    b = data.encode() if isinstance(data, str) else data
    return hashlib.sha256(b).hexdigest()


@dataclass(frozen=True)
class ToolResult:
    content: Any
    ok: bool = True
    digest: str = ""  # equivalence digest used by shadow mode
    nbytes: int = 0
    duration_s: float = 0.0
    cpu_s: float = 0.0

    @classmethod
    def of(cls, content: str, ok: bool = True, duration_s: float = 0.0, cpu_s: float = 0.0,
           equiv: str | None = None) -> ToolResult:  # fmt: skip
        return cls(content, ok, digest(equiv if equiv is not None else f"{ok}\0{content}"),
                   len(content.encode()), duration_s, cpu_s)  # fmt: skip


@dataclass(frozen=True)
class Proposal:
    """A concrete call the predictor thinks is next, with calibrated ``p``."""

    call: ToolCall
    p: float
    sources: tuple[str, ...] = ()


class CandidateSource(Protocol):
    def observe(self, call: ToolCall, result: ToolResult) -> None: ...
    def propose(self) -> list[Proposal]: ...
