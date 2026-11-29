"""Engine metrics (PRD 9.8)."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Metrics:
    real_calls: int = 0
    eligible_calls: int = 0  # real calls whose class is speculable
    speculations_issued: int = 0
    speculations_started: int = 0
    speculations_done: int = 0
    hits: int = 0
    partial_hits: int = 0
    cache_hits: int = 0
    misses: int = 0
    squashes: Counter[str] = field(default_factory=Counter)
    refused: Counter[str] = field(default_factory=Counter)  # proposals the policy refused
    seconds_saved: float = 0.0
    cpu_seconds_wasted: float = 0.0
    inr_saved: float = 0.0
    inr_wasted: float = 0.0
    shadow_compared: int = 0
    shadow_would_hit: int = 0
    shadow_would_partial: int = 0
    shadow_mismatches: int = 0
    shadow_by_tool: Counter[str] = field(default_factory=Counter)  # compared, per tool
    shadow_mismatch_by_tool: Counter[str] = field(default_factory=Counter)
    useful: int = 0  # speculations whose result was (or would have been) used

    @property
    def accuracy(self) -> float:
        return self.useful / self.speculations_done if self.speculations_done else 0.0

    @property
    def coverage(self) -> float:
        served = self.hits + self.partial_hits + self.cache_hits + self.shadow_would_hit
        return served / self.eligible_calls if self.eligible_calls else 0.0

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["squashes"] = dict(sorted(self.squashes.items()))
        d["refused"] = dict(sorted(self.refused.items()))
        d["shadow_by_tool"] = dict(sorted(self.shadow_by_tool.items()))
        d["shadow_mismatch_by_tool"] = dict(sorted(self.shadow_mismatch_by_tool.items()))
        d["accuracy"] = self.accuracy
        d["coverage"] = self.coverage
        return d
