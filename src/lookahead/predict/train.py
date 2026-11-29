"""Training data passes and model fitting (PRD 8.2, 8.3).

Two streaming passes over the LTF files, so the full dataset never sits in
memory:

* :func:`first_pass` collects training token sequences (M0, M1), the
  popular calls per (agent, tool) and the agent vocabulary, and keeps the
  sequences of the requested evaluation splits.
* :func:`second_pass` builds sampled M2 rows and argument-ranker groups for
  the train and validation splits, causally (features from the prefix only).

Day 7 adds :func:`fit_m4` (perceptron), :func:`fit_m3` (GRU), temperature
scaling (:func:`m2_temperature`, and inside the M3/M4 fits),
:func:`expert_dists` + :func:`~lookahead.predict.mix.tune` for MIX, and
:func:`fit_calibrators` (isotonic, from a validation replay).

Only ``train`` repos are used for fitting; ``validation`` repos for early
stopping, temperatures, MIX parameters and isotonic calibration; ``test``
repos only by the evaluation.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from lookahead.predict import gru as gru_mod
from lookahead.predict.args import Popular, candidates, labels, popular_from_counts, rank_features
from lookahead.predict.calibrate import Calibrator, fit_temperature
from lookahead.predict.events import BOS_EVENT, CLASS_INDEX, Seq
from lookahead.predict.features import SessionState
from lookahead.predict.gbdt import ArgRanker, NameGBDT
from lookahead.predict.gru import GRU
from lookahead.predict.ngram import FrequencyModel, KneserNey
from lookahead.predict.perceptron import Perceptron
from lookahead.predict.runtime import M4, ArgsModel, NameModel, m4_inputs

SplitOf = Callable[[Seq], str | None]


@dataclass
class FirstPass:
    train_tokens: list[list[str]] = field(default_factory=list)
    #: (event codes, agent) per training session, for M3/M4
    train_codes: list[tuple[bytes, str]] = field(default_factory=list)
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


def first_pass(
    seqs: Iterable[Seq],
    split_of: SplitOf,
    keep: set[str],
    keep_filter: Callable[[Seq, str], bool] | None = None,
) -> FirstPass:
    """``keep``: splits whose sequences are kept in memory (optionally only
    those passing ``keep_filter(seq, split)``)."""
    fp = FirstPass()
    for s in seqs:
        split = split_of(s)
        fp.sessions_by_split[str(split)] += 1
        if split in keep and (keep_filter is None or keep_filter(s, split)):
            fp.kept.append(s)
        if split != "train":
            continue
        fp.train_tokens.append([c.tool for c in s.events])
        fp.train_codes.append((bytes(c.code for c in s.events), s.agent))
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


# -- day 7: M3, M4, temperatures, MIX, calibration ------------------------------------------


def code_sessions(
    codes: Iterable[tuple[bytes, str]], agent_codes: dict[str, int]
) -> list[tuple[bytes, int]]:
    return [(c, agent_codes.get(a, 0)) for c, a in codes]


def seq_codes(seqs: Iterable[Seq], agent_codes: dict[str, int]) -> list[tuple[bytes, int]]:
    return [(bytes(c.code for c in s.events), agent_codes.get(s.agent, 0)) for s in seqs]


def _points(seqs: Iterable[Seq], agent_codes: dict[str, int]) -> Iterable[tuple[SessionState, Any]]:
    """``(state before the point, true first event)``; the caller must feed
    the step's events to ``state.update`` through the yielded callback."""
    for s in sorted(seqs, key=lambda q: q.session_id):
        state = SessionState(agent_code=agent_codes.get(s.agent, 0))
        for i, step in s.targets():
            yield state, (s.events[i], step)


def fit_m4(
    fp: FirstPass,
    agent_codes: dict[str, int],
    val: list[Seq],
    seed: int,
    epochs: int = 3,
) -> tuple[Perceptron, list[float]]:
    """Perceptron on training sessions; ``T`` fitted on validation points
    (replayed online, as deployed)."""
    m4 = Perceptron.empty()
    acc = m4.fit(code_sessions(fp.train_codes, agent_codes), epochs=epochs, seed=seed)
    probe = M4(_copy_perceptron(m4))
    z, y = [], []
    for state, (first, step) in _points(val, agent_codes):
        z.append(probe.model.scores(m4_inputs(state, m4.bits)).astype(np.float64))
        y.append(CLASS_INDEX[first.tool])
        for c in step:
            probe.observe(state, c)
            state.update(c)
    m4.temperature = fit_temperature(np.asarray(z), np.asarray(y))
    return m4, acc


def _copy_perceptron(m: Perceptron) -> Perceptron:
    return Perceptron(m.w.copy(), m.bias.copy(), m.bits, m.temperature)


def fit_m3(
    fp: FirstPass,
    agent_codes: dict[str, int],
    val: list[Seq],
    seed: int,
    log: Callable[[str], None] | None = None,
    **kw: Any,
) -> tuple[GRU, list[dict[str, float]]]:
    """GRU with early stopping on validation sessions; ``T`` fitted on the
    validation prediction points."""
    n_agents = max(agent_codes.values(), default=0) + 1
    train = code_sessions(fp.train_codes, agent_codes)
    val_codes = seq_codes(val, agent_codes)
    model, hist = gru_mod.fit(train, val_codes, n_agents, seed=seed, log=log, **kw)
    z, y = [], []
    for s in sorted(val, key=lambda q: q.session_id):
        a = agent_codes.get(s.agent, 0)
        h = model.step(model.zero_state(), BOS_EVENT, a)
        n = 0
        for i, step in s.targets():
            for c in s.events[n:i]:
                h = model.step(h, c.code, a)
            n = i
            z.append(model.logits(h).astype(np.float64))
            y.append(CLASS_INDEX[step[0].tool])
    model.temperature = fit_temperature(np.asarray(z), np.asarray(y))
    return model, hist


def m2_temperature(m2: NameGBDT, rows: Rows, columns: Sequence[int] | None = None) -> float:
    x = np.asarray(rows.x)
    if columns is not None:
        x = x[:, list(columns)]
    return fit_temperature(m2.raw_batch(x), np.asarray(rows.y))


def expert_dists(
    seqs: list[Seq], experts: Sequence[NameModel], agent_codes: dict[str, int]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Expert name distributions at every validation point (N x K x V), the
    true class and the user key, with online experts updated as deployed."""
    d, y, keys = [], [], []
    for state, (first, step) in _points(seqs, agent_codes):
        d.append([e.dist(state) for e in experts])
        y.append(CLASS_INDEX[first.tool])
        keys.append(state.agent_code)
        for c in step:
            for e in experts:
                e.observe(state, c)
            state.update(c)
    return np.asarray(d), np.asarray(y), np.asarray(keys)


def fit_calibrators(rec: Any, min_points: int = 2000) -> dict[str, Calibrator]:
    """One isotonic calibrator per model from a validation replay
    (:func:`lookahead.predict.evaluate.run` records, uncalibrated)."""
    agents = np.asarray(rec.agent)
    out = {}
    for name, r in rec.models.items():
        pts = np.asarray(r.cand_point, dtype=int)
        ranks = np.ones(len(pts), dtype=int)
        for j in range(1, len(pts)):  # candidates of a point are stored in rank order
            if pts[j] == pts[j - 1]:
                ranks[j] = ranks[j - 1] + 1
        out[name] = Calibrator.fit(
            np.asarray(r.cand_p_raw), np.asarray(r.cand_hit), agents[pts].tolist(), ranks,
            min_points,
        )  # fmt: skip
    return out
