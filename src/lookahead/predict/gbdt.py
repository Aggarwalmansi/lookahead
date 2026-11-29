"""LightGBM models: M2 tool-name classifier and the argument ranker (PRD 8.2,
8.3). Thin wrappers so the rest of the package does not touch LightGBM's
API; single-row prediction is a plain ``list[float]`` call."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np

from lookahead.predict.args import RANK_CATEGORICAL, RANK_FEATURES
from lookahead.predict.events import CLASSES
from lookahead.predict.features import CATEGORICAL, FEATURE_NAMES

M2_PARAMS: dict[str, Any] = {
    "objective": "multiclass",
    "num_class": len(CLASSES),
    # chosen on validation repos under the 2 ms latency budget (CORRECTIONS 27)
    "learning_rate": 0.05,
    "num_leaves": 63,
    "min_data_in_leaf": 200,
    "cat_smooth": 50.0,
    "max_cat_to_onehot": 32,
    "feature_fraction": 0.9,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "verbose": -1,
    "num_threads": 0,
    "deterministic": True,
    "force_row_wise": True,
}
RANK_PARAMS: dict[str, Any] = {
    "objective": "lambdarank",
    "metric": "ndcg",
    "eval_at": [1, 3],
    "learning_rate": 0.1,
    "num_leaves": 31,
    "min_data_in_leaf": 50,
    "verbose": -1,
    "num_threads": 0,
    "deterministic": True,
    "force_row_wise": True,
}


class _Booster:
    def __init__(self, booster: lgb.Booster) -> None:
        self.booster = booster

    def save(self, path: Path) -> None:
        self.booster.save_model(str(path))

    @property
    def best_iteration(self) -> int:
        return int(self.booster.best_iteration or self.booster.current_iteration())


class NameGBDT(_Booster):
    """M2: P(next tool | features)."""

    name = "M2"

    @classmethod
    def fit(
        cls,
        x: np.ndarray,
        y: np.ndarray,
        x_val: np.ndarray,
        y_val: np.ndarray,
        seed: int,
        rounds: int = 1000,
        columns: Sequence[int] | None = None,
    ) -> NameGBDT:
        """Fit on all features, or on ``columns`` only (ablations)."""
        params = {**M2_PARAMS, "seed": seed}
        cols = list(columns) if columns is not None else list(range(len(FEATURE_NAMES)))
        if columns is not None:
            x, x_val = x[:, cols], x_val[:, cols]
        train = lgb.Dataset(
            x,
            y,
            feature_name=[FEATURE_NAMES[i] for i in cols],
            categorical_feature=[cols.index(i) for i in CATEGORICAL if i in cols],
            free_raw_data=False,
        )
        val = lgb.Dataset(x_val, y_val, reference=train)
        b = lgb.train(
            params,
            train,
            rounds,
            valid_sets=[val],
            callbacks=[lgb.early_stopping(30, verbose=False)],
        )
        return cls(b)

    @classmethod
    def load(cls, path: Path) -> NameGBDT:
        return cls(lgb.Booster(model_file=str(path)))

    def predict_batch(self, x: np.ndarray) -> np.ndarray:
        out = self.booster.predict(x, num_iteration=self.best_iteration, num_threads=1)
        return np.asarray(out)

    def raw_batch(self, x: np.ndarray) -> np.ndarray:
        """Per-class raw scores (logits of the softmax)."""
        out = self.booster.predict(
            x, num_iteration=self.best_iteration, num_threads=1, raw_score=True
        )
        return np.asarray(out)

    def predict_one(self, row: Sequence[float], temperature: float = 1.0) -> list[float]:
        x = np.asarray([row], dtype=np.float64)
        if temperature == 1.0:
            return [float(v) for v in self.predict_batch(x)[0]]
        z = self.raw_batch(x)[0] / temperature
        e = np.exp(z - np.max(z))
        return [float(v) for v in e / e.sum()]


class ArgRanker(_Booster):
    """Scores candidates within a group (higher = more likely)."""

    @classmethod
    def fit(
        cls,
        x: np.ndarray,
        y: np.ndarray,
        groups: Sequence[int],
        x_val: np.ndarray,
        y_val: np.ndarray,
        groups_val: Sequence[int],
        seed: int,
        rounds: int = 200,
    ) -> ArgRanker:
        params = {**RANK_PARAMS, "seed": seed}
        train = lgb.Dataset(
            x,
            y,
            group=list(groups),
            feature_name=list(RANK_FEATURES),
            categorical_feature=list(RANK_CATEGORICAL),
            free_raw_data=False,
        )
        val = lgb.Dataset(x_val, y_val, group=list(groups_val), reference=train)
        b = lgb.train(
            params,
            train,
            rounds,
            valid_sets=[val],
            callbacks=[lgb.early_stopping(20, verbose=False)],
        )
        return cls(b)

    @classmethod
    def load(cls, path: Path) -> ArgRanker:
        return cls(lgb.Booster(model_file=str(path)))

    def score(self, rows: Sequence[Sequence[float]]) -> list[float]:
        if not rows:
            return []
        out = self.booster.predict(
            np.asarray(rows, dtype=np.float64), num_iteration=self.best_iteration, num_threads=1
        )
        return [float(v) for v in out]
