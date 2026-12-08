"""An oracle candidate source for live replay (PRD 13.5 "oracle predictor").

It knows the commands the recorded run executed, in order, and after the
n-th real command proposes the (n+1)-th with ``p = 1``. This is the upper
bound on what any predictor can achieve on the same recording.
"""

from __future__ import annotations

from collections.abc import Sequence

from lookahead.agent.env import command_call
from lookahead.engine.types import Proposal, ToolCall, ToolResult


class RecordingOracle:
    def __init__(self, actions: Sequence[str]) -> None:
        self.actions = list(actions)
        self.n = 0

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        self.n += 1

    def propose(self) -> list[Proposal]:
        if self.n >= len(self.actions):
            return []
        return [Proposal(command_call(self.actions[self.n]), 1.0, ("oracle",))]
