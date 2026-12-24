"""Candidates named in the user's prompt (``docs/REMOTE_EXPERIMENT_DESIGN.md``).

If the prompt says "fix issues 12, 15 and 18" and the agent calls
``get_issue(number=12)``, the next calls are probably ``get_issue`` with 15
and 18. :class:`PromptItems` proposes them.

**A template comes only from a real call.** A call becomes a template when
exactly one of its arguments is an item of the prompt. Its siblings, the
other prompt items of the same shape, fill that argument; everything else is
copied from the agent's own call.

**Tool output is never read.** The proposals are a function of the prompt and
of the agent's real calls, so text in an output cannot choose or change one.
They carry no provenance label: the policy's content check
(:class:`~lookahead.effects.taint.TaintTracker`) decides, as for any call.

**Not used by the gateway.** MCP does not show the user's prompt to a server,
so a client would have to pass it on. For now only the benchmark uses this.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from lookahead.engine.types import CandidateSource, Proposal, ToolCall, ToolResult

__all__ = ["Combined", "PromptItems", "items_in", "shape"]

_TOKEN = re.compile(r"[^\s,;\"'`<>()\[\]{}]+")
_TRAILING = ".:!?"


def shape(item: str) -> str | None:
    """What makes two items siblings; ``None`` for an ordinary word.

    Numbers; URLs of one origin; paths with one extension.
    """
    if item.isascii() and item.isdigit():
        return "number"
    m = re.match(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]+)", item)
    if m:
        return f"url:{m.group(1).lower()}"
    m = re.fullmatch(r"[\w./-]*\w\.([A-Za-z][A-Za-z0-9]{0,7})", item)
    return f"path:{m.group(1).lower()}" if m else None


def items_in(prompt: str) -> list[str]:
    """The prompt's items in order, without repeats. ``#12`` counts as ``12``."""
    out: dict[str, None] = {}
    for tok in _TOKEN.findall(prompt):
        t = tok.rstrip(_TRAILING).removeprefix("#")
        if shape(t) is not None:
            out.setdefault(t)
    return list(out)


class PromptItems:
    """Proposes the prompt's items the agent has not fetched yet.

    ``p`` is the share of past proposals the agent went on to call, starting
    from ``prior`` with the weight of ``weight`` observations.
    """

    def __init__(self, prompt: str, prior: float = 0.5, weight: float = 2.0) -> None:
        self.items = items_in(prompt)
        self.prior, self.weight = prior, weight
        self._template: tuple[ToolCall, str, bool] | None = None
        self._called: set[str] = set()
        self._proposed: set[str] = set()

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        self._called.add(call.key)
        hits = [
            k
            for k, v in call.args.items()
            if isinstance(v, str | int) and not isinstance(v, bool) and str(v) in self.items
        ]
        if len(hits) == 1:
            self._template = (call, hits[0], isinstance(call.args[hits[0]], int))

    def propose(self) -> list[Proposal]:
        if self._template is None:
            return []
        call, arg, as_int = self._template
        kind = shape(str(call.args[arg]))
        used = len(self._proposed & self._called)
        p = (self.prior * self.weight + used) / (self.weight + len(self._proposed))
        out: list[Proposal] = []
        for item in self.items:
            if shape(item) != kind:
                continue
            args = {**call.args, arg: int(item) if as_int else item}
            c = ToolCall(call.server, call.tool, args, call.package)
            if c.key not in self._called:
                self._proposed.add(c.key)
                out.append(Proposal(c, p, ()))
        return out


class Combined:
    """Several sources in priority order; the first proposal of a call wins."""

    def __init__(self, sources: Sequence[CandidateSource]) -> None:
        self.sources = list(sources)

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        for s in self.sources:
            s.observe(call, result)

    def propose(self) -> list[Proposal]:
        out: dict[str, Proposal] = {}
        for s in self.sources:
            for p in s.propose():
                out.setdefault(p.call.key, p)
        return list(out.values())
