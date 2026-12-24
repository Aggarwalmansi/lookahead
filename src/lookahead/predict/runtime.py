"""Predictor runtime (PRD 8.6): name model x argument ranker -> top-K calls.

``predict(state)`` returns up to ``k`` :class:`Candidate` s with
``p = P(name) * P(args | name)`` for the ``top_names`` most likely tools,
mapped through the model's isotonic calibrator when one is loaded, plus
the name distribution (whose END entry is ``p_end``). ``update(state,
call)`` feeds the observed call to the online parts. The same object runs
in offline evaluation, so measured latency is the deployed code path.

Name models: M0 (frequency), M1 (Kneser-Ney, online), M2 (LightGBM,
temperature-scaled), M3 (GRU), M4 (perceptron, online) and MIX (Hedge
mixture of M1, M2, M4; the default). Each adapter memoises its distribution
per ``(state.uid, len(state.calls))``, so MIX and a stand-alone expert that
share one object compute it once per point.

A bundle is a directory ``<root>/<hash>/`` with the LightGBM models, the
M1 counts, the M3/M4 weights (``.npy``) and ``meta.json`` (training data
hash, metrics, vocabularies, temperatures, MIX parameters, calibrators);
``hash`` is the sha256 of the files, so a bundle is immutable.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from lookahead.predict import perceptron as perc
from lookahead.predict.args import Popular, candidates, rank_features, softmax
from lookahead.predict.calibrate import Calibrator
from lookahead.predict.events import BOS_EVENT, CLASS_INDEX, CLASSES, END, Call
from lookahead.predict.features import SessionState
from lookahead.predict.gbdt import ArgRanker, NameGBDT
from lookahead.predict.gru import GRU, PARAM_NAMES
from lookahead.predict.mix import HedgeState
from lookahead.predict.ngram import FrequencyModel, KneserNey
from lookahead.predict.perceptron import Perceptron

END_INDEX = CLASSES.index(END)


class NameModel(Protocol):
    name: str

    def dist(self, state: SessionState) -> list[float]: ...

    def observe(self, state: SessionState, call: Call) -> None: ...


class _Memo:
    """Caches one distribution per ``(state.uid, len(state.calls))``."""

    _key: tuple[int, int] | None = None
    _val: list[float] | None = None

    def _cached(self, state: SessionState) -> list[float] | None:
        return self._val if self._key == (state.uid, len(state.calls)) else None

    def _store(self, state: SessionState, val: list[float]) -> list[float]:
        self._key, self._val = (state.uid, len(state.calls)), val
        return val


class M0(NameModel):
    name = "M0"

    def __init__(self, model: FrequencyModel) -> None:
        self.model = model

    def dist(self, state: SessionState) -> list[float]:
        return self.model.predict(state.tokens)

    def observe(self, state: SessionState, call: Call) -> None:
        pass


class M1(_Memo, NameModel):
    def __init__(self, model: KneserNey, online: bool = True, name: str | None = None) -> None:
        self.model = model
        self.online = online
        self.name = name or ("M1" if online else "M1-static")

    def dist(self, state: SessionState) -> list[float]:
        return self._cached(state) or self._store(state, self.model.predict(state.tokens))

    def observe(self, state: SessionState, call: Call) -> None:
        if self.online:
            self.model.update_seq(state.tokens, call.tool)


class M2(_Memo, NameModel):
    def __init__(
        self,
        model: NameGBDT,
        temperature: float = 1.0,
        columns: Sequence[int] | None = None,
        name: str = "M2",
    ) -> None:
        self.model = model
        self.temperature = temperature
        self.columns = list(columns) if columns is not None else None
        self.name = name

    def dist(self, state: SessionState) -> list[float]:
        hit = self._cached(state)
        if hit is not None:
            return hit
        row = state.name_features()
        if self.columns is not None:
            row = [row[i] for i in self.columns]
        return self._store(state, self.model.predict_one(row, self.temperature))

    def observe(self, state: SessionState, call: Call) -> None:
        pass


class M3(_Memo, NameModel):
    """GRU; the hidden state of each live session is advanced lazily."""

    name = "M3"
    MAX_STATES = 256

    def __init__(self, model: GRU) -> None:
        self.model = model
        self.hidden: dict[int, tuple[int, np.ndarray]] = {}

    def dist(self, state: SessionState) -> list[float]:
        hit = self._cached(state)
        if hit is not None:
            return hit
        n, h = self.hidden.pop(state.uid, (0, None))
        if h is None:
            h = self.model.step(self.model.zero_state(), BOS_EVENT, state.agent_code)
        for c in state.calls[n:]:
            h = self.model.step(h, c.code, state.agent_code)
        self.hidden[state.uid] = (len(state.calls), h)
        if len(self.hidden) > self.MAX_STATES:
            self.hidden.pop(next(iter(self.hidden)))
        return self._store(state, self.model.dist(h))

    def observe(self, state: SessionState, call: Call) -> None:
        pass


def m4_inputs(state: SessionState, bits: int) -> list[int]:
    codes = [c.code for c in state.calls[-perc.H :]]
    return perc.inputs(codes, state.agent_code, bits)


class M4(_Memo, NameModel):
    """Perceptron; learns online from every observed call."""

    def __init__(self, model: Perceptron, online: bool = True) -> None:
        self.model = model
        self.online = online
        self.name = "M4" if online else "M4-static"

    def dist(self, state: SessionState) -> list[float]:
        hit = self._cached(state)
        if hit is not None:
            return hit
        return self._store(state, self.model.dist(m4_inputs(state, self.model.bits)))

    def observe(self, state: SessionState, call: Call) -> None:
        if self.online:
            self.model.train_step(m4_inputs(state, self.model.bits), CLASS_INDEX[call.tool])


class MIX(_Memo, NameModel):
    """Hedge mixture of experts, weights per user key (agent code).

    With ``shared=True`` the experts are also run stand-alone by the caller
    (offline evaluation), which feeds them; MIX then only reads them."""

    def __init__(
        self,
        experts: Sequence[NameModel],
        eta: float,
        alpha: float,
        prior: Sequence[float],
        shared: bool = False,
        adapt: bool = True,
        name: str | None = None,
    ) -> None:
        self.experts = list(experts)
        self.hedge = HedgeState(eta, alpha, np.asarray(prior, dtype=np.float64))
        self.shared = shared
        self.adapt = adapt
        self.name = name or ("MIX" if adapt else "MIX-static")
        self._last: tuple[tuple[int, int], np.ndarray] | None = None

    def weights(self, state: SessionState) -> np.ndarray:
        return self.hedge.get(state.agent_code)

    def dist(self, state: SessionState) -> list[float]:
        hit = self._cached(state)
        if hit is not None:
            return hit
        d = np.asarray([e.dist(state) for e in self.experts])
        self._last = ((state.uid, len(state.calls)), d)
        mixed = self.weights(state) @ d
        return self._store(state, [float(v) for v in mixed / mixed.sum()])

    def observe(self, state: SessionState, call: Call) -> None:
        last = self._last
        if (
            self.adapt
            and call.first_in_step
            and last is not None
            and last[0] == (state.uid, len(state.calls))
        ):
            self.hedge.update(state.agent_code, last[1][:, CLASS_INDEX[call.tool]])
        if not self.shared:
            for e in self.experts:
                e.observe(state, call)


@dataclass(slots=True)
class Candidate:
    tool: str
    tool_raw: str
    sig: str
    p: float
    p_name: float
    p_args: float
    sources: tuple[str, ...]
    p_raw: float = -1.0  # before calibration (-1: not calibrated)
    path: str | None = None  # hash of the primary path argument (lets a runtime concretize it)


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
                Candidate(
                    tool,
                    c.tool_raw,
                    c.sig,
                    dist[i] * pa,
                    dist[i],
                    pa,
                    tuple(sorted(c.srcs)),
                    path=c.path,
                )
            )
    out.sort(key=lambda c: -c.p)
    return out[:k]


def calibrate(cands: list[Candidate], cal: Calibrator | None, agent: str) -> list[Candidate]:
    """Map ranked candidate probabilities through ``cal`` (order kept)."""
    if cal is None:
        return cands
    for c, p in zip(cands, cal.apply([c.p for c in cands], agent), strict=True):
        c.p_raw = c.p
        c.p = p
    return cands


@dataclass
class Predictor:
    """One name model plus the shared args model and its calibrator."""

    names: NameModel
    args: ArgsModel
    k: int = 5
    top_names: int = 3
    calibrator: Calibrator | None = None

    def start(self, agent: str) -> SessionState:
        return SessionState(agent_code=self.args.agent_code(agent))

    def predict(self, state: SessionState, agent: str) -> tuple[list[float], list[Candidate]]:
        dist = self.names.dist(state)
        cands = combine(dist, lambda t: self.args.scored(state, t, agent), self.k, self.top_names)
        return dist, calibrate(cands, self.calibrator, agent)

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
    # Tokens are interned: the JSON parser makes a new string for every occurrence, and
    # those copies would also keep the parser's memory from being returned to the system.
    m = KneserNey(order=int(d["order"]), discount=float(d["discount"]))
    for mi, rows in enumerate(d["tables"]):
        for g, c in rows:
            gram = tuple(map(sys.intern, g))
            m.tables[mi][gram] = c
            m.ctx_total[mi][gram[:-1]] += c
            m.ctx_types[mi][gram[:-1]] += 1
    return m


@dataclass
class Extras:
    """Day-7 parts of a bundle (all optional)."""

    m2_temperature: float = 1.0
    m3: GRU | None = None
    m4: Perceptron | None = None
    mix: dict[str, Any] | None = None  # {"eta", "alpha", "prior", "experts"}
    calibrators: dict[str, Calibrator] | None = None


def save_bundle(
    root: Path,
    m2: NameGBDT,
    ranker: ArgRanker,
    m1: KneserNey,
    m0: FrequencyModel,
    args: ArgsModel,
    meta: dict[str, Any],
    extras: Extras | None = None,
) -> Path:
    ex = extras or Extras()
    tmp = root / "_tmp"
    if tmp.exists():
        for f in tmp.iterdir():
            f.unlink()
    tmp.mkdir(parents=True, exist_ok=True)
    m2.save(tmp / "m2.txt")
    ranker.save(tmp / "ranker.txt")
    (tmp / "m1.json").write_text(json.dumps(_m1_to_json(m1)), encoding="utf-8")
    if ex.m3 is not None:
        for k in PARAM_NAMES:
            np.save(tmp / f"m3_{k}.npy", ex.m3.params[k], allow_pickle=False)
    if ex.m4 is not None:
        for k, v in ex.m4.to_npz().items():
            np.save(tmp / f"m4_{k}.npy", v, allow_pickle=False)
    full_meta = {
        **meta,
        "classes": list(CLASSES),
        "m0_counts": dict(m0.counts),
        "recall": args.recall,
        "agent_codes": args.agent_codes,
        "popular": {f"{a}\t{t}": v for (a, t), v in args.popular.items()},
        "m2_temperature": ex.m2_temperature,
        "m3_temperature": ex.m3.temperature if ex.m3 is not None else None,
        "mix": ex.mix,
        "calibrators": {k: c.to_json() for k, c in sorted((ex.calibrators or {}).items())},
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


MODELS = ("M0", "M1", "M2", "M3", "M4", "MIX")


@dataclass
class Bundle:
    path: Path
    meta: dict[str, Any]
    m0: FrequencyModel
    m1: KneserNey
    m2: NameGBDT
    args: ArgsModel
    m3: GRU | None = None
    m4: Perceptron | None = None
    calibrators: dict[str, Calibrator] = field(default_factory=dict)

    def name_model(self, model: str, online: bool = True) -> NameModel:
        """A fresh adapter; online parts (M1 counts, M4 weights) are copied,
        so two predictors from one bundle do not share state."""
        t2 = float(self.meta.get("m2_temperature") or 1.0)
        if model == "M0":
            return M0(self.m0)
        if model == "M1":
            return M1(copy.deepcopy(self.m1), online)
        if model == "M2":
            return M2(self.m2, t2)
        if model == "M3" and self.m3 is not None:
            return M3(self.m3)
        if model == "M4" and self.m4 is not None:
            return M4(copy.deepcopy(self.m4), online)
        if model == "MIX" and self.meta.get("mix"):
            mx = self.meta["mix"]
            experts = [self.name_model(e, online) for e in mx["experts"]]
            return MIX(experts, mx["eta"], mx["alpha"], mx["prior"], adapt=online)
        raise ValueError(f"bundle has no model {model!r}")

    def predictor(
        self, model: str = "MIX", online: bool = True, calibrated: bool = True
    ) -> Predictor:
        cal = self.calibrators.get(model) if calibrated else None
        return Predictor(self.name_model(model, online), self.args, calibrator=cal)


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
    m3 = None
    if (path / "m3_E.npy").exists():
        m3 = GRU(
            {k: np.load(path / f"m3_{k}.npy", allow_pickle=False) for k in PARAM_NAMES},
            float(meta.get("m3_temperature") or 1.0),
        )
    m4 = None
    if (path / "m4_w.npy").exists():
        m4 = Perceptron.from_npz(
            {k: np.load(path / f"m4_{k}.npy", allow_pickle=False) for k in ("w", "bias", "meta")}
        )
    cals = {k: Calibrator.from_json(v) for k, v in (meta.get("calibrators") or {}).items()}
    return Bundle(path, meta, m0, m1, NameGBDT.load(path / "m2.txt"), args, m3, m4, cals)
