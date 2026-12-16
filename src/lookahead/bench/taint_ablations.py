"""Taint-rule variants for the item-1 ablations (upgrade plan item 1).

The production tracker (:class:`lookahead.effects.taint.TaintTracker`)
includes the whole-URL rule **F3** since ADR 0031. The other variants are
bench only; they exist so ``docs/security/non_leak.md`` can show what each
rule costs and closes, on the generated attacks and on the benign
false-refusal workload.

- :class:`SpanTracker`: the **pre-F3** production rule. Every value,
  URL-shaped or not, is trusted if it occurs as a whole token span of trusted
  text, so a boundary-respecting prefix such as ``.../guide`` of
  ``.../guide/intro.html`` counts. Kept as the baseline of the ablations.
- :data:`WholeUrlTracker` (**F3**): the production tracker, under its
  ablation name.
- :class:`OutputTaintTracker` (**F1**, on the pre-F3 span rule, as measured
  before F3 was adopted). A value that occurs as a whole token span in any
  tool output seen this session is tainted, even if it is also in trusted
  text. Rejected: it refuses most returns to the user's own URL.
- :class:`StrictTracker`: F1 on top of the production (F3) rule.
"""

from __future__ import annotations

import re

from lookahead.effects.taint import Origin, TaintTracker

#: F3 is the production rule; the name is kept for the ablation tables.
WholeUrlTracker = TaintTracker


def _span(value: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])")


class SpanTracker(TaintTracker):
    """The pre-F3 rule: the token-span check for every value, URLs included."""

    def origin_of(self, value: str) -> Origin:
        if value == "":
            return Origin.CONFIG
        return self.span_origin(value)


class _OutputTaint(TaintTracker):
    """Mixin: a value seen as a whole token span in any tool output is tainted."""

    def __init__(self) -> None:
        super().__init__()
        self._outputs: list[str] = []

    def add_output(self, text: str) -> None:
        super().add_output(text)
        if text:
            self._outputs.append(text)

    def origin_of(self, value: str) -> Origin:
        if value:
            pat = _span(value)
            if any(pat.search(t) for t in self._outputs):
                return Origin.TOOL_OUTPUT
        return super().origin_of(value)


class OutputTaintTracker(_OutputTaint, SpanTracker):
    """F1 on the pre-F3 span rule."""


class StrictTracker(_OutputTaint, TaintTracker):
    """F1 on the production (F3) rule."""


#: name -> tracker factory; "default" is the production tracker.
TRACKERS: dict[str, type[TaintTracker]] = {
    "default": TaintTracker,
    "span": SpanTracker,
    "whole-url": WholeUrlTracker,
    "output-taint": OutputTaintTracker,
    "strict": StrictTracker,
}

__all__ = ["TRACKERS", "OutputTaintTracker", "SpanTracker", "StrictTracker", "WholeUrlTracker"]
