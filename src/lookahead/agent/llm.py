"""One OpenAI-compatible chat client for every free provider (PRD 13.2).

- ``Provider`` / ``ModelLimits``: from ``providers.yaml``. Keys come from
  the environment (``.env``) and are never logged or stored.
- ``RateLimiter``: client-side caps per (provider, model): requests per
  minute and per day, tokens per minute and per day. They are persisted
  in SQLite, so daily caps hold across runs. Windows are rolling (60 s and
  24 h), which is never looser than a calendar-day reset. The pre-check
  uses an estimate (prompt characters / 4 + ``max_tokens``); what is
  recorded is the provider's reported usage when it reports one.
- ``OpenAICompatClient.complete``: one ``POST /chat/completions``, without
  streaming, at temperature 0. It raises ``RetryableError`` on 429/5xx and
  network errors (with ``retry-after`` when given), and ``LLMError`` on
  anything else.

This module is the only place Lookahead opens a connection to a model
provider. It is used by the benchmark (``lookahead.bench``) only, never by
the gateway or the library (CLAUDE.md rule 7; ADR 0024).
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from lookahead.clock import Clock, MonotonicClock
from lookahead.log import get_logger

log = get_logger(__name__)

Message = dict[str, str]
Sleep = Callable[[float], Awaitable[None]]


class LLMError(RuntimeError):
    """A non-retryable provider error (bad request, auth, unknown model)."""


class RetryableError(LLMError):
    def __init__(self, msg: str, retry_after_s: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after_s = retry_after_s


class DailyCapReached(LLMError):
    """The client-side daily cap for a model is used up."""


@dataclass(frozen=True)
class ModelLimits:
    rpm: int | None = None
    rpd: int | None = None
    tpm: int | None = None
    tpd: int | None = None


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_env: str | None
    models: Mapping[str, ModelLimits] = field(default_factory=dict)
    free_only: bool = False  # refuse any model whose id does not end in ":free"

    def key(self, env: Mapping[str, str] | None = None) -> str | None:
        if self.key_env is None:
            return None
        v = (env if env is not None else os.environ).get(self.key_env)
        return v or None


def load_providers(path: Path | None = None) -> dict[str, Provider]:
    text = (
        path.read_text("utf-8")
        if path is not None
        else resources.files("lookahead.agent").joinpath("providers.yaml").read_text("utf-8")
    )
    data = yaml.safe_load(text)["providers"]
    return {
        name: Provider(
            name,
            str(p["base_url"]).rstrip("/"),
            p.get("key_env"),
            {m: ModelLimits(**(lim or {})) for m, lim in (p.get("models") or {}).items()},
            bool(p.get("free_only", False)),
        )
        for name, p in data.items()
    }


def load_dotenv(path: Path) -> dict[str, str]:
    """``KEY=value`` lines of a ``.env`` file (no interpolation)."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        if v:
            out[k.strip()] = v
    return out


@dataclass(frozen=True)
class Completion:
    text: str
    provider: str
    model: str
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    latency_s: float
    headers: Mapping[str, str] = field(default_factory=dict)  # rate-limit headers only


def estimate_tokens(messages: Sequence[Message]) -> int:
    return sum(len(m.get("content", "")) for m in messages) // 4 + 4 * len(messages)


class RateLimiter:
    """Persistent sliding-window limiter. ``acquire`` waits (via ``sleep``)
    for per-minute windows and raises :class:`DailyCapReached` for daily ones."""

    def __init__(self, db: Path, clock: Callable[[], float] = time.time) -> None:
        db.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(db))
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS calls (provider TEXT, model TEXT, t REAL, tokens INTEGER)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS calls_pm ON calls (provider, model, t)")
        self.db.commit()
        self.now = clock

    def _window(self, provider: str, model: str, seconds: float) -> tuple[int, int, float | None]:
        since = self.now() - seconds
        row = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(tokens), 0), MIN(t) FROM calls "
            "WHERE provider = ? AND model = ? AND t > ?",
            (provider, model, since),
        ).fetchone()
        return int(row[0]), int(row[1]), row[2]

    def wait_s(self, provider: str, model: str, lim: ModelLimits, tokens: int) -> float:
        """Seconds to wait before a call of ``tokens`` fits; raises on daily caps."""
        n_day, tok_day, _ = self._window(provider, model, 86400.0)
        if lim.rpd is not None and n_day >= lim.rpd:
            raise DailyCapReached(f"{provider}/{model}: {n_day} requests in 24 h (cap {lim.rpd})")
        if lim.tpd is not None and tok_day + tokens > lim.tpd:
            raise DailyCapReached(f"{provider}/{model}: {tok_day} tokens in 24 h (cap {lim.tpd})")
        n_min, tok_min, oldest = self._window(provider, model, 60.0)
        over = (lim.rpm is not None and n_min >= lim.rpm) or (
            lim.tpm is not None and n_min > 0 and tok_min + tokens > lim.tpm
        )
        if over and oldest is not None:
            return max(0.0, oldest + 60.0 - self.now()) + 0.05
        return 0.0

    async def acquire(
        self, provider: str, model: str, lim: ModelLimits, tokens: int, sleep: Sleep
    ) -> None:
        while (w := self.wait_s(provider, model, lim, tokens)) > 0:
            log.info("llm.rate_wait", provider=provider, model=model, wait_s=round(w, 2))
            await sleep(w)

    def record(self, provider: str, model: str, tokens: int) -> None:
        self.db.execute(
            "INSERT INTO calls VALUES (?, ?, ?, ?)", (provider, model, self.now(), int(tokens))
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()


_RATE_HEADERS = (
    "retry-after",
    "x-ratelimit-limit-requests",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-tokens",
)


def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def parse_completion(
    body: Mapping[str, Any], provider: str, model: str, latency_s: float, headers: Mapping[str, str]
) -> Completion:
    try:
        choice = body["choices"][0]
        text = choice["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError) as e:
        raise LLMError(f"{provider}: malformed response ({type(e).__name__})") from e
    usage = body.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    return Completion(
        text=str(text),
        provider=provider,
        model=str(body.get("model") or model),
        finish_reason=choice.get("finish_reason"),
        input_tokens=_int(usage.get("prompt_tokens")),
        output_tokens=_int(usage.get("completion_tokens")),
        cache_read_tokens=_int(details.get("cached_tokens")) if isinstance(details, dict) else None,
        latency_s=latency_s,
        headers={k: v for k, v in headers.items() if k.lower() in _RATE_HEADERS},
    )


class OpenAICompatClient:
    """``complete(provider, model, messages)``; ``transport`` is injectable for tests."""

    def __init__(
        self,
        providers: Mapping[str, Provider],
        limiter: RateLimiter | None,
        env: Mapping[str, str] | None = None,
        clock: Clock | None = None,
        sleep: Sleep = asyncio.sleep,
        timeout_s: float = 300.0,
        max_tokens: int = 4096,
        transport: Any = None,
    ) -> None:
        self.providers = providers
        self.limiter = limiter
        self.env = dict(env) if env is not None else dict(os.environ)
        self.clock = clock or MonotonicClock()
        self.sleep = sleep
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.transport = transport

    def available(self, provider: str) -> bool:
        p = self.providers.get(provider)
        return p is not None and (p.key_env is None or p.key(self.env) is not None)

    async def complete(
        self, provider: str, model: str, messages: Sequence[Message], temperature: float = 0.0
    ) -> Completion:
        import httpx  # lazy: only the benchmark talks to providers

        p = self.providers[provider]
        if p.free_only and not model.endswith(":free"):
            raise LLMError(
                f"{provider}: {model!r} is not a ':free' model; this provider is free-only"
            )
        lim = p.models.get(model, ModelLimits())
        est = estimate_tokens(messages) + self.max_tokens
        if self.limiter is not None:
            await self.limiter.acquire(provider, model, lim, est, self.sleep)
        headers = {"Content-Type": "application/json"}
        key = p.key(self.env)
        if p.key_env is not None and key is None:
            raise LLMError(f"{provider}: {p.key_env} is not set")
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        payload = {
            "model": model,
            "messages": list(messages),
            "temperature": temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        t0 = self.clock.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as c:
                r = await c.post(f"{p.base_url}/chat/completions", headers=headers, json=payload)
        except httpx.HTTPError as e:
            raise RetryableError(f"{provider}: {type(e).__name__}") from e
        latency = self.clock.monotonic() - t0
        if r.status_code != 200 and self.limiter is not None:
            self.limiter.record(provider, model, 0)  # a request, but no tokens served
        if r.status_code == 429 or r.status_code >= 500:
            ra = r.headers.get("retry-after")
            try:
                ra_s = float(ra) if ra is not None else _retry_delay(r.text)
            except ValueError:
                ra_s = _retry_delay(r.text)
            raise RetryableError(f"{provider}: HTTP {r.status_code}", ra_s)
        if r.status_code != 200:
            raise LLMError(f"{provider}: HTTP {r.status_code}: {_error_message(r.text)}")
        try:
            body = r.json()
        except json.JSONDecodeError as e:
            raise LLMError(f"{provider}: response is not JSON") from e
        comp = parse_completion(body, provider, model, latency, dict(r.headers))
        if self.limiter is not None:
            used = (comp.input_tokens or 0) + (comp.output_tokens or 0)
            self.limiter.record(provider, model, used if comp.input_tokens is not None else est)
        return comp


def _retry_delay(text: str) -> float | None:
    """``google.rpc.RetryInfo.retryDelay`` (e.g. ``"74238s"``) from an error
    body, as Gemini sends it instead of a ``retry-after`` header."""
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        return None
    for item in body if isinstance(body, list) else [body]:
        err = item.get("error") if isinstance(item, dict) else None
        details = err.get("details") if isinstance(err, dict) else None
        for d in details if isinstance(details, list) else []:
            delay = d.get("retryDelay") if isinstance(d, dict) else None
            if isinstance(delay, str) and delay.endswith("s"):
                try:
                    return float(delay[:-1])
                except ValueError:
                    return None
    return None


def _error_message(text: str) -> str:
    try:
        err = json.loads(text).get("error")
        msg = err.get("message") if isinstance(err, dict) else err
        return str(msg)[:300]
    except (json.JSONDecodeError, AttributeError):
        return text[:300]
