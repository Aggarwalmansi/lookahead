"""Predictor runtime (PRD 8.6): name model x argument ranker -> top-K calls.

``predict(state)`` returns up to ``k`` :class:`Candidate` s with
``p = P(name) * P(args | name)`` for the ``top_names`` most likely tools,
plus ``p_end``. ``update(state, call)`` feeds the observed call to the
online parts. The same object runs in offline evaluation, so measured
latency is the deployed code path.

A bundle is a directory ``<root>/<hash>/`` with the LightGBM models, the
M1 counts and ``meta.json`` (training data hash, metrics, vocabularies);
``hash`` is the sha256 of the files, so a bundle is immutable.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from lookahead.predict.args import Popular, candidates, rank_features, softmax
from lookahead.predict.events import CLASSES, END, Call
from lookahead.predict.features import SessionState
from lookahead.predict.gbdt import ArgRanker, NameGBDT
from lookahead.predict.ngram import FrequencyModel, KneserNey

END_INDEX = CLASSES.index(END)


class NameModel(Protocol):
    name: str

    def dist(self, state: SessionState) -> list[float]: ...

    def observe(self, state: SessionState, call: Call) -> None: ...


class M0(NameModel):
    name = "M0"

    def __init__(self, model: FrequencyModel) -> None:
        self.model = model

    def dist(self, state: SessionState) -> list[float]:
        return self.model.predict(state.tokens)

    def observe(self, state: SessionState, call: Call) -> None:
        pass


class M1(NameModel):
    def __init__(self, model: KneserNey, online: bool = True) -> None:
        self.model = model
        self.online = online
        self.name = "M1" if online else "M1-static"

    def dist(self, state: SessionState) -> list[float]:
        return self.model.predict(state.tokens)

    def observe(self, state: SessionState, call: Call) -> None:
        if self.online:
            self.model.update_seq(state.tokens, call.tool)


class M2(NameModel):
    name = "M2"

    def __init__(self, model: NameGBDT) -> None:
        self.model = model

    def dist(self, state: SessionState) -> list[float]:
        return self.model.predict_one(state.name_features())

    def observe(self, state: SessionState, call: Call) -> None:
        pass


@dataclass(slots=True)
class Candidate:
    tool: str
    tool_raw: str
    sig: str
    p: float
    p_name: float
    p_args: float
    sources: tuple[str, ...]


@dataclass
class ArgsModel:
    ranker: ArgRanker
    popular: Popular
    recall: dict[str, float]
    agent_codes: dict[str, int]

    def agent_code(self, agent: str) -> int:
        return self.agent_codes.get(agent, 0)

    def scored(self, state: SessionState, tool: str, agent: str) -> list[tuple[Any, float]]:
        cands = candidates(state, tool, agent, self.popular)
        if not cands:
            return []
        scores = self.ranker.score(rank_features(state, cands, self.agent_code(agent)))
        r = self.recall.get(tool, 0.0)
        return [(c, r * p) for c, p in zip(cands, softmax(scores), strict=True)]


def combine(
    dist: Sequence[float],
    args_for: Any,
    k: int = 5,
    top_names: int = 3,
) -> list[Candidate]:
    """Top-``k`` complete calls from a name distribution and an args scorer
    ``args_for(tool) -> [(Cand, p_args)]``. END is never a candidate call."""
    order = sorted(range(len(dist)), key=lambda i: -dist[i])
    out: list[Candidate] = []
    for i in [i for i in order if i != END_INDEX][:top_names]:
        tool = CLASSES[i]
        for c, pa in args_for(tool):
            out.append(
                Candidate(tool, c.tool_raw, c.sig, dist[i] * pa, dist[i], pa, tuple(sorted(c.srcs)))
            )
    out.sort(key=lambda c: -c.p)
    return out[:k]


@dataclass
class Predictor:
    """One name model plus the shared args model."""

    names: NameModel
    args: ArgsModel
    k: int = 5
    top_names: int = 3

    def start(self, agent: str) -> SessionState:
        return SessionState(agent_code=self.args.agent_code(agent))

    def predict(self, state: SessionState, agent: str) -> tuple[list[float], list[Candidate]]:
        dist = self.names.dist(state)
        cands = combine(dist, lambda t: self.args.scored(state, t, agent), self.k, self.top_names)
        return dist, cands

    def update(self, state: SessionState, call: Call) -> None:
        self.names.observe(state, call)
        state.update(call)


# -- bundles ----------------------------------------------------------------------------


def _m1_to_json(m: KneserNey) -> dict[str, Any]:
    return {
        "order": m.n - 1,
        "discount": m.d,
        "tables": [[[list(g), c] for g, c in t.items()] for t in m.tables],
    }


def _m1_from_json(d: dict[str, Any]) -> KneserNey:
    m = KneserNey(order=int(d["order"]), discount=float(d["discount"]))
    for mi, rows in enumerate(d["tables"]):
        for g, c in rows:
            gram = tuple(g)
            m.tables[mi][gram] = c
            m.ctx_total[mi][gram[:-1]] += c
            m.ctx_types[mi][gram[:-1]] += 1
    return m


def save_bundle(
    root: Path,
    m2: NameGBDT,
    ranker: ArgRanker,
    m1: KneserNey,
    m0: FrequencyModel,
    args: ArgsModel,
    meta: dict[str, Any],
) -> Path:
    tmp = root / "_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    m2.save(tmp / "m2.txt")
    ranker.save(tmp / "ranker.txt")
    (tmp / "m1.json").write_text(json.dumps(_m1_to_json(m1)), encoding="utf-8")
    full_meta = {
        **meta,
        "classes": list(CLASSES),
        "m0_counts": dict(m0.counts),
        "recall": args.recall,
        "agent_codes": args.agent_codes,
        "popular": {f"{a}\t{t}": v for (a, t), v in args.popular.items()},
    }
    (tmp / "meta.json").write_text(
        json.dumps(full_meta, indent=1, sort_keys=True), encoding="utf-8"
    )
    h = hashlib.sha256()
    for f in sorted(tmp.iterdir()):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    dest = root / h.hexdigest()[:16]
    if dest.exists():
        for f in tmp.iterdir():
            f.unlink()
        tmp.rmdir()
    else:
        tmp.rename(dest)
    return dest


@dataclass
class Bundle:
    path: Path
    meta: dict[str, Any]
    m0: FrequencyModel
    m1: KneserNey
    m2: NameGBDT
    args: ArgsModel

    def predictor(self, model: str = "M2", online: bool = True) -> Predictor:
        names: NameModel
        if model == "M0":
            names = M0(self.m0)
        elif model == "M1":
            names = M1(self.m1, online)
        else:
            names = M2(self.m2)
        return Predictor(names, self.args)


def load_bundle(path: Path) -> Bundle:
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    if meta.get("classes") != list(CLASSES):
        raise ValueError("bundle was trained with another tool vocabulary")
    m0 = FrequencyModel()
    m0.counts.update(meta["m0_counts"])
    popular: Popular = {}
    for key, v in meta["popular"].items():
        a, t = key.split("\t", 1)
        popular[(a, t)] = [(raw, args, sig) for raw, args, sig in v]
    args = ArgsModel(
        ArgRanker.load(path / "ranker.txt"), popular, meta["recall"], meta["agent_codes"]
    )
    m1 = _m1_from_json(json.loads((path / "m1.json").read_text(encoding="utf-8")))
    return Bundle(path, meta, m0, m1, NameGBDT.load(path / "m2.txt"), args)
