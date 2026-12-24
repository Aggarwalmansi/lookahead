"""Model prices from ``pricing.yaml`` (PRD 11.3) and per-call cost.

Prices are USD per million tokens. A request is priced on its own: its
prompt length (input + cache read + cache write tokens) selects a tier, and
the call date selects scheduled price changes. Unknown models cost ``None``,
never a guess.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from lookahead.ltf.schema import LLMCall

PRICING_FILE = Path(__file__).resolve().parent / "pricing.yaml"
DEFAULT_TTL = "5m"
LONG_TTL = "1h"
_VERSION = re.compile(r"\d{1,2}(-|$)")


@dataclass(frozen=True, slots=True)
class Prices:
    input: float
    cache_read: float | None
    output: float
    cache_write: dict[str, float] = field(default_factory=dict)

    def write_price(self, ttl: str) -> float:
        """Write price for ``ttl``; providers without a write charge cost input."""
        if ttl in self.cache_write:
            return self.cache_write[ttl]
        if self.cache_write:
            return min(self.cache_write.values())
        return self.input

    def read_price(self) -> float:
        return self.input if self.cache_read is None else self.cache_read


@dataclass(frozen=True, slots=True)
class ModelPrice:
    model: str
    provider: str
    base: Prices
    tiers: tuple[tuple[int, dict[str, Any]], ...]
    changes: tuple[tuple[date, dict[str, Any]], ...]
    min_cacheable_tokens: int | None
    source_url: str
    verified_on: str

    def prices(self, prompt_tokens: int = 0, on: date | None = None) -> Prices:
        p = self.base
        if on is not None:
            for start, over in self.changes:
                if on >= start:
                    p = _apply(p, over)
        for threshold, over in self.tiers:
            if prompt_tokens > threshold:
                p = _apply(p, over)
        return p


def _apply(p: Prices, over: dict[str, Any]) -> Prices:
    upd: dict[str, Any] = {
        k: float(over[k]) for k in ("input", "cache_read", "output") if k in over
    }
    if "cache_write" in over:
        upd["cache_write"] = {str(k): float(v) for k, v in over["cache_write"].items()}
    return replace(p, **upd)


@dataclass(frozen=True, slots=True)
class Pricing:
    version: str
    sha256: str
    models: dict[str, ModelPrice]

    def lookup(self, model: str | None) -> ModelPrice | None:
        """Exact id, else the longest known id that prefixes ``model``
        (``claude-opus-5-5-20261101`` -> ``claude-opus-5-5``). A suffix that is
        a version (``claude-opus-5`` for ``claude-opus-5-7``) is another model."""
        if not model:
            return None
        if model in self.models:
            return self.models[model]
        best = [
            k
            for k in self.models
            if model.startswith(k + "-") and not _VERSION.match(model[len(k) + 1 :])
        ]
        return self.models[max(best, key=len)] if best else None

    @property
    def label(self) -> str:
        return f"{self.version}+{self.sha256[:8]}"


def load_pricing(path: str | Path = PRICING_FILE) -> Pricing:
    raw = Path(path).read_bytes()
    data = yaml.safe_load(raw)
    models: dict[str, ModelPrice] = {}
    for name, m in data["models"].items():
        base = Prices(
            input=float(m["input"]),
            cache_read=None if m.get("cache_read") is None else float(m["cache_read"]),
            output=float(m["output"]),
            cache_write={str(k): float(v) for k, v in (m.get("cache_write") or {}).items()},
        )
        models[name] = ModelPrice(
            model=name,
            provider=str(m["provider"]),
            base=base,
            tiers=tuple(
                (int(t["above_prompt_tokens"]), t)
                for t in sorted(m.get("tiers") or [], key=lambda t: t["above_prompt_tokens"])
            ),
            changes=tuple(
                (date.fromisoformat(str(c["effective_from"])), c)
                for c in sorted(m.get("changes") or [], key=lambda c: str(c["effective_from"]))
            ),
            min_cacheable_tokens=m.get("min_cacheable_tokens"),
            source_url=str(m["source_url"]),
            verified_on=str(m["verified_on"]),
        )
    return Pricing(
        version=str(data["version"]),
        sha256=hashlib.sha256(raw).hexdigest(),
        models=models,
    )


def prompt_tokens(lc: LLMCall) -> int:
    return (lc.input_tokens or 0) + (lc.cache_read_tokens or 0) + (lc.cache_write_tokens or 0)


def call_cost(lc: LLMCall, pricing: Pricing, on: date | None = None) -> float | None:
    """USD cost of one LLM call, or ``None`` if the model or usage is unknown."""
    mp = pricing.lookup(lc.model)
    if mp is None or lc.input_tokens is None:
        return None
    p = mp.prices(prompt_tokens(lc), on)
    w = lc.cache_write_tokens or 0
    w1h = min(lc.cache_write_1h_tokens or 0, w)
    usd = (
        lc.input_tokens * p.input
        + (lc.cache_read_tokens or 0) * p.read_price()
        + (w - w1h) * p.write_price(DEFAULT_TTL)
        + w1h * p.write_price(LONG_TTL)
        + (lc.output_tokens or 0) * p.output
    )
    return usd / 1e6
