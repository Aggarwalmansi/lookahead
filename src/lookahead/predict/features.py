"""Causal session state and M2 features (PRD 8.2).

:class:`SessionState` is updated with one :class:`Call` at a time and
answers questions about the history only, so the same object drives
offline evaluation and the runtime. :meth:`SessionState.name_features`
gives M2's feature vector:

* last 1-4 canonical tools (categorical codes; begin-of-session padded);
* last status (categorical), ``test_failed`` / ``has_traceback`` of the last
  output;
* calls since the last edit / test run / read (99 = never);
* distinct files read and edited so far;
* call index and step index;
* agent id (categorical, from the training vocabulary);
* paths mentioned in the last output; run length of the last tool;
  fraction of calls so far that were edits.

The PRD's "fraction of session elapsed" is left out: it needs the session's
end time, which no causal predictor knows (CORRECTIONS 25).
"""

from __future__ import annotations

import itertools
from collections import Counter
from dataclasses import dataclass, field

from lookahead.predict.events import BOS, CLASS_INDEX, END, Call

READS = frozenset({"read_file", "list_dir", "search_text", "search_files", "git_read"})
EDITS = frozenset({"edit_file", "write_file"})
STATUS_CODES = {"ok": 0, "error": 1, "timeout": 2, "cancelled": 3, "denied": 4}
NEVER = 99.0
NO_STATUS = len(STATUS_CODES)  # categorical code for "no previous call"

FEATURE_NAMES: tuple[str, ...] = (
    "last1",
    "last2",
    "last3",
    "last4",
    "last_status",
    "last_test_failed",
    "last_traceback",
    "since_edit",
    "since_test",
    "since_read",
    "n_files_read",
    "n_files_edited",
    "call_index",
    "step_index",
    "agent",
    "last_mentions",
    "last_run_length",
    "edit_fraction",
)
CATEGORICAL: tuple[int, ...] = (0, 1, 2, 3, 4, 14)
BOS_CODE = len(CLASS_INDEX)  # one past the last class
_UIDS = itertools.count(1)


@dataclass
class SessionState:
    agent_code: int = 0
    #: unique per state object; keys per-point caches of the name models
    uid: int = field(default_factory=lambda: next(_UIDS))
    calls: list[Call] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)
    files_read: set[str] = field(default_factory=set)
    files_edited: set[str] = field(default_factory=set)
    last_edit: int = -1
    last_test: int = -1
    last_read: int = -1
    edits: int = 0
    run_length: int = 0
    step: int = 0
    # argument history
    sig_count: Counter[str] = field(default_factory=Counter)
    sig_last: dict[str, int] = field(default_factory=dict)
    sig_call: dict[str, Call] = field(default_factory=dict)
    mention_last: dict[str, int] = field(default_factory=dict)
    mention_count: Counter[str] = field(default_factory=Counter)
    read_version: dict[str, int] = field(default_factory=dict)  # path -> index read
    edit_version: dict[str, int] = field(default_factory=dict)  # path -> index edited
    templates: dict[str, Call] = field(default_factory=dict)  # tool -> latest call

    def update(self, c: Call) -> None:
        i = len(self.calls)
        prev = self.tokens[-1] if self.tokens else None
        self.run_length = self.run_length + 1 if prev == c.tool else 1
        self.calls.append(c)
        self.tokens.append(c.tool)
        self.step = c.step
        if c.is_end:
            return
        if c.tool in EDITS:
            self.edits += 1
            self.last_edit = i
            if c.path:
                self.files_edited.add(c.path)
                self.edit_version[c.path] = i
        elif c.tool == "run_tests":
            self.last_test = i
        elif c.tool in READS:
            self.last_read = i
            if c.path:
                self.files_read.add(c.path)
                self.read_version[c.path] = i
        self.sig_count[c.sig] += 1
        self.sig_last[c.sig] = i
        self.sig_call[c.sig] = c
        self.templates[c.tool] = c
        for m in c.mentions:
            self.mention_last[m] = i
            self.mention_count[m] += 1

    def _since(self, j: int) -> float:
        return float(len(self.calls) - 1 - j) if j >= 0 else NEVER

    def name_features(self) -> list[float]:
        last = [CLASS_INDEX.get(t, BOS_CODE) for t in self.tokens[-4:]][::-1]
        last += [BOS_CODE] * (4 - len(last))
        lc = self.calls[-1] if self.calls else None
        n = len(self.calls)
        return [
            *map(float, last),
            float(STATUS_CODES.get(lc.status, 0)) if lc else float(NO_STATUS),
            float(lc.test_failed) if lc else 0.0,
            float(lc.has_traceback) if lc else 0.0,
            self._since(self.last_edit),
            self._since(self.last_test),
            self._since(self.last_read),
            float(len(self.files_read)),
            float(len(self.files_edited)),
            float(n),
            float(self.step),
            float(self.agent_code),
            float(len(lc.mentions)) if lc else 0.0,
            float(self.run_length),
            self.edits / n if n else 0.0,
        ]

    @property
    def history(self) -> list[str]:
        return self.tokens


def token_history(calls: list[Call]) -> list[str]:
    return [c.tool for c in calls] or [BOS]


__all__ = ["END", "FEATURE_NAMES", "SessionState"]
