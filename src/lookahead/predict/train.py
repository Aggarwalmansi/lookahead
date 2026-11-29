"""Training data passes and model fitting (PRD 8.2, 8.3).

Two streaming passes over the LTF files, so the full dataset never sits in
memory:

* :func:`first_pass` collects training token sequences (M0, M1), the
  popular calls per (agent, tool) and the agent vocabulary, and keeps the
  sequences of the requested evaluation splits.
* :func:`second_pass` builds sampled M2 rows and argument-ranker groups for
  the train and validation splits, causally (features from the prefix only).

Only ``train`` repos are used for fitting; ``validation`` repos for early
stopping (and day-7 calibration); ``test`` repos only by the evaluation.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from lookahead.predict.args import Popular, candidates, labels, popular_from_counts, rank_features
from lookahead.predict.events import CLASS_INDEX, Seq
from lookahead.predict.features import SessionState
from lookahead.predict.gbdt import ArgRanker, NameGBDT
from lookahead.predict.ngram import FrequencyModel, KneserNey
from lookahead.predict.runtime import ArgsModel

SplitOf = Callable[[Seq], str | None]


@dataclass
class FirstPass:
    train_tokens: list[list[str]] = field(default_factory=list)
    pop_counts: dict[tuple[str, str], Counter[str]] = field(default_factory=dict)
    pop_examples: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    agents: Counter[str] = field(default_factory=Counter)
    sessions_by_split: Counter[str] = field(default_factory=Counter)
    kept: list[Seq] = field(default_factory=list)

    def popular(self) -> Popular:
        return popular_from_counts(self.pop_counts, self.pop_examples)

    def agent_codes(self) -> dict[str, int]:
        """Code 0 is reserved for agents unseen in training."""
        return {a: i + 1 for i, (a, _) in enumerate(sorted(self.agents.items()))}


def first_pass(seqs: Iterable[Seq], split_of: SplitOf, keep: set[str]) -> FirstPass:
    fp = FirstPass()
    for s in seqs:
        split = split_of(s)
        fp.sessions_by_split[str(split)] += 1
        if split in keep:
            fp.kept.append(s)
        if split != "train":
            continue
        fp.train_tokens.append([c.tool for c in s.events])
        fp.agents[s.agent] += 1
        for c in s.events:
            if c.is_end:
                continue
            fp.pop_counts.setdefault((s.agent, c.tool), Counter())[c.sig] += 1
            fp.pop_examples.setdefault(c.sig, (c.tool_raw, c.args))
    return fp


@dataclass
class Rows:
    x: list[list[float]] = field(default_factory=list)
    y: list[int] = field(default_factory=list)
    rx: list[list[float]] = field(default_factory=list)
    ry: list[int] = field(default_factory=list)
    groups: list[int] = field(default_factory=list)
    groups_total: Counter[str] = field(default_factory=Counter)
    groups_covered: Counter[str] = field(default_factory=Counter)


def second_pass(
    seqs: Iterable[Seq],
    split_of: SplitOf,
    popular: Popular,
    agent_codes: dict[str, int],
    seed: int,
    m2_rate: float,
    rank_rate: float,
) -> dict[str, Rows]:
    rng = random.Random(seed)
    out = {"train": Rows(), "validation": Rows()}
    for s in seqs:
        split = split_of(s)
        if split not in out:
            continue
        rows = out[split]
        state = SessionState(agent_code=agent_codes.get(s.agent, 0))
        for i, step in s.targets():
            first = s.events[i]
            if rng.random() < m2_rate:
                rows.x.append(state.name_features())
                rows.y.append(CLASS_INDEX[first.tool])
            if not first.is_end and rng.random() < rank_rate:
                truth = [c for c in step if c.tool == first.tool]
                cands = candidates(state, first.tool, s.agent, popular)
                lab = labels(cands, truth)
                rows.groups_total[first.tool] += 1
                if any(lab):
                    rows.groups_covered[first.tool] += 1
                    if len(cands) > 1:
                        rows.rx.extend(rank_features(state, cands, state.agent_code))
                        rows.ry.extend(lab)
                        rows.groups.append(len(cands))
            for c in step:
                state.update(c)
    return out


@dataclass
class Trained:
    m0: FrequencyModel
    m1: KneserNey
    m2: NameGBDT
    ranker: ArgRanker
    args: ArgsModel


def fit_all(fp: FirstPass, rows: dict[str, Rows], seed: int, order: int = 4) -> Trained:
    m0 = FrequencyModel()
    m0.fit(fp.train_tokens)
    m1 = KneserNey(order=order)
    m1.fit(fp.train_tokens)
    tr, va = rows["train"], rows["validation"]
    m2 = NameGBDT.fit(
        np.asarray(tr.x), np.asarray(tr.y), np.asarray(va.x), np.asarray(va.y), seed=seed
    )
    ranker = ArgRanker.fit(
        np.asarray(tr.rx), np.asarray(tr.ry), tr.groups,
        np.asarray(va.rx), np.asarray(va.ry), va.groups, seed=seed,
    )  # fmt: skip
    recall = {t: tr.groups_covered[t] / n for t, n in tr.groups_total.items() if n}
    args = ArgsModel(ranker, fp.popular(), recall, fp.agent_codes())
    return Trained(m0, m1, m2, ranker, args)
