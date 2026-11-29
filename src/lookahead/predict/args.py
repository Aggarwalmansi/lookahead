"""Argument candidates and their ranker (PRD 8.3).

For a predicted tool ``n``, candidates are complete calls (signatures) from:

* ``repeat``: earlier calls of the same tool in this session, most recent
  first. This covers the exact last test command (edit -> test), ``git
  diff`` / ``git status`` after edits, and repeated searches.
* ``mention``: for ``read_file``, paths named in the last two steps'
  outputs (tracebacks, grep hits, failing tests), each with the session's
  latest ``read_file`` call as the template, with and without its region
  arguments (line, offset, ...).
* ``edited``: for ``read_file``, files edited in the last 5 calls (re-read
  after an edit).
* ``popular``: the most frequent calls of that tool for this agent in the
  training data (``submit``, ``git status``, ...).

PRD items that need the text of paths are not possible offline, because
LTF stores only path hashes: parent directories for ``list_dir``, and
"files imported by the last-read file". They are deferred to the runtime,
which sees outputs in memory (CORRECTIONS 25).

The ranker is LightGBM ``lambdarank`` over the features below, trained on
groups where the true tool is ``n``. ``P(a | n)`` is the softmax of its
scores times ``recall[n]``: the share of training groups whose true call
was among the candidates. Day 7 calibrates the final probability.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from lookahead.predict.events import CLASS_INDEX, Call, signature, with_path
from lookahead.predict.features import SessionState

MAX_REPEAT = 5
MAX_MENTION_PATHS = 6
MAX_POPULAR = 3
MENTION_STEPS = 2
EDIT_WINDOW = 5

RANK_FEATURES: tuple[str, ...] = (
    "src_repeat",
    "src_mention",
    "src_edited",
    "src_popular",
    "stripped",
    "since_sig",
    "sig_count",
    "since_mention",
    "mention_count",
    "path_read",
    "path_unchanged_since_read",
    "path_edited",
    "since_path_edit",
    "popular_rank",
    "tool",
    "agent",
    "last_tool",
    "last_test_failed",
    "n_cands",
)
RANK_CATEGORICAL: tuple[int, ...] = (14, 15, 16)


@dataclass(slots=True)
class Cand:
    tool: str
    tool_raw: str
    sig: str
    path: str | None
    srcs: set[str] = field(default_factory=set)
    stripped: bool = False
    popular_rank: int = 99


#: (agent, tool) -> [(tool_raw, hashed args, sig)], most frequent first.
Popular = dict[tuple[str, str], list[tuple[str, dict[str, Any], str]]]


def popular_from_counts(
    counts: dict[tuple[str, str], Counter[str]],
    examples: dict[str, tuple[str, dict[str, Any]]],
    min_count: int = 20,
) -> Popular:
    out: Popular = {}
    for key, c in counts.items():
        top = [
            (examples[s][0], examples[s][1], s)
            for s, n in c.most_common(MAX_POPULAR)
            if n >= min_count
        ]
        if top:
            out[key] = top
    return out


def _path_of(args: dict[str, Any]) -> str | None:
    for v in args.values():
        if isinstance(v, dict) and set(v) == {"path"}:
            return str(v["path"])
    return None


def candidates(state: SessionState, tool: str, agent: str, popular: Popular) -> list[Cand]:
    out: dict[str, Cand] = {}

    def add(c: Cand, src: str) -> None:
        if c.sig in out:
            out[c.sig].srcs.add(src)
            out[c.sig].popular_rank = min(out[c.sig].popular_rank, c.popular_rank)
        else:
            c.srcs.add(src)
            out[c.sig] = c

    # repeat
    seen = 0
    for prev in reversed(state.calls):
        if prev.tool != tool or prev.sig in out:
            continue
        add(Cand(tool, prev.tool_raw, prev.sig, prev.path), "repeat")
        seen += 1
        if seen >= MAX_REPEAT:
            break
    if tool == "read_file":
        template = state.templates.get(tool)
        if template is not None:
            tmpl_raw, tmpl_args = template.tool_raw, template.args
        else:
            pop = next((p for p in popular.get((agent, tool), []) if _path_of(p[1])), None)
            tmpl_raw, tmpl_args = (pop[0], pop[1]) if pop else ("", {})
        if tmpl_raw:
            paths: list[tuple[str, str]] = []
            last_step = state.step
            for prev in reversed(state.calls):
                if prev.step < last_step - (MENTION_STEPS - 1):
                    break
                paths.extend((m, "mention") for m in prev.mentions)
            n = len(state.calls)
            for p, j in state.edit_version.items():
                if n - 1 - j < EDIT_WINDOW:
                    paths.append((p, "edited"))
            used: set[str] = set()
            for p, src in paths:
                if p in used:
                    continue
                if len(used) >= MAX_MENTION_PATHS:
                    break
                used.add(p)
                for strip in (False, True):
                    args = with_path(tmpl_args, p, strip)
                    if _path_of(args) != p:
                        continue
                    add(Cand(tool, tmpl_raw, signature(tmpl_raw, args), p, stripped=strip), src)
    for r, (raw, args, sig) in enumerate(popular.get((agent, tool), [])):
        add(Cand(tool, raw, sig, _path_of(args), popular_rank=r), "popular")
    return list(out.values())


def rank_features(state: SessionState, cands: Sequence[Cand], agent_code: int) -> list[list[float]]:
    n = len(state.calls)
    last = state.calls[-1] if state.calls else None
    rows = []
    for c in cands:
        p = c.path
        read_at = state.read_version.get(p, -1) if p else -1
        edit_at = state.edit_version.get(p, -1) if p else -1
        sig_at = state.sig_last.get(c.sig, -1)
        men_at = state.mention_last.get(p, -1) if p else -1
        rows.append(
            [
                float("repeat" in c.srcs),
                float("mention" in c.srcs),
                float("edited" in c.srcs),
                float("popular" in c.srcs),
                float(c.stripped),
                float(n - 1 - sig_at) if sig_at >= 0 else 99.0,
                float(state.sig_count.get(c.sig, 0)),
                float(n - 1 - men_at) if men_at >= 0 else 99.0,
                float(state.mention_count.get(p, 0)) if p else 0.0,
                float(read_at >= 0),
                float(read_at >= 0 and read_at > edit_at),
                float(edit_at >= 0),
                float(n - 1 - edit_at) if edit_at >= 0 else 99.0,
                float(c.popular_rank),
                float(CLASS_INDEX.get(c.tool, 0)),
                float(agent_code),
                float(CLASS_INDEX.get(last.tool, 0)) if last else float(len(CLASS_INDEX)),
                float(last.test_failed) if last else 0.0,
                float(len(cands)),
            ]
        )
    return rows


def softmax(scores: Sequence[float]) -> list[float]:
    if not scores:
        return []
    m = max(scores)
    e = [math.exp(s - m) for s in scores]
    z = sum(e)
    return [x / z for x in e]


def labels(cands: Sequence[Cand], truth: Sequence[Call]) -> list[int]:
    sigs = {c.sig for c in truth}
    return [int(c.sig in sigs) for c in cands]
