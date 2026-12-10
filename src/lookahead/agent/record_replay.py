"""LLM record and replay (PRD 13.3; ADR 0009).

1. **Record** (baseline, speculation off): ``RecordingModel`` makes the real
   calls and keeps, per step, the request hash, the response text, the
   measured latency, the token usage, and the provider and model used.
2. **Replay** (any configuration): ``ReplayModel`` serves step ``i`` from
   the recording after waiting the recorded latency (``sleep``: real or
   virtual).
3. **Guard**: the hash of each replayed request must equal the recorded
   one. Lossless speculation guarantees this, so a mismatch is a
   correctness bug. It raises :class:`ReplayMismatch` and fails the run.

A baseline must use one model throughout (PRD 13.2). If the fallback chain
switches provider or model mid-task, ``RecordingModel`` raises
:class:`ModelSwitched` and the run is discarded.

**Privacy.** A recording stores request *hashes* and the model's responses;
replay needs the responses. It never stores prompts, and so never stores
file contents the agent read. Recordings live under ``data/bench/``,
which git ignores.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from lookahead.agent.fallback import FallbackChain
from lookahead.agent.llm import Completion, Message, Sleep
from lookahead.agent.prompts import parse_actions
from lookahead.ltf.canonical import dumps_canonical, sha256_hex

RECORDING_VERSION = 1


def request_hash(messages: Sequence[Message]) -> str:
    """sha256 of the canonical JSON of the request messages (role + content)."""
    return sha256_hex(
        dumps_canonical([{"role": m["role"], "content": m["content"]} for m in messages])
    )


class ReplayMismatch(AssertionError):
    """A replayed prompt differs from the recorded one: speculation was not lossless."""


class ReplayExhausted(RuntimeError):
    pass


class ModelSwitched(RuntimeError):
    """The fallback chain changed provider or model during a baseline recording."""


class Model(Protocol):
    async def query(self, messages: Sequence[Message]) -> Completion: ...


@dataclass
class RecordedCall:
    i: int
    request_hash: str
    text: str
    latency_s: float
    provider: str
    model: str
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None

    def completion(self) -> Completion:
        return Completion(
            text=self.text,
            provider=self.provider,
            model=self.model,
            finish_reason=self.finish_reason,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            latency_s=self.latency_s,
        )


@dataclass
class Recording:
    task_id: str
    provider: str | None = None
    model: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    calls: list[RecordedCall] = field(default_factory=list)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        head = {
            "record": "header",
            "version": RECORDING_VERSION,
            "task_id": self.task_id,
            "provider": self.provider,
            "model": self.model,
            "meta": self.meta,
        }
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(head, sort_keys=True) + "\n")
            for c in self.calls:
                fh.write(json.dumps({"record": "llm", **asdict(c)}, sort_keys=True) + "\n")
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> Recording:
        rec: Recording | None = None
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                d = json.loads(line)
                kind = d.pop("record")
                if kind == "header":
                    if d.get("version") != RECORDING_VERSION:
                        raise ValueError(f"{path}: recording version {d.get('version')}")
                    rec = cls(d["task_id"], d.get("provider"), d.get("model"), d.get("meta") or {})
                elif kind == "llm" and rec is not None:
                    rec.calls.append(RecordedCall(**d))
        if rec is None:
            raise ValueError(f"{path}: no header")
        return rec

    def actions(self) -> list[str]:
        """The commands the agent executed, in order: one per response that
        holds exactly one action (the others were format errors)."""
        out: list[str] = []
        for c in self.calls:
            a = parse_actions(c.text)
            if len(a) == 1:
                out.append(a[0])
        return out


class RecordingModel:
    def __init__(self, chain: FallbackChain, recording: Recording) -> None:
        self.chain = chain
        self.recording = recording

    async def query(self, messages: Sequence[Message]) -> Completion:
        rec = self.recording
        comp = await self.chain.complete(messages)
        if rec.provider is None:
            rec.provider, rec.model = comp.provider, comp.model
        elif (comp.provider, comp.model) != (rec.provider, rec.model):
            raise ModelSwitched(
                f"step {len(rec.calls)}: {rec.provider}/{rec.model} -> {comp.provider}/{comp.model}"
            )
        rec.calls.append(
            RecordedCall(
                i=len(rec.calls),
                request_hash=request_hash(messages),
                text=comp.text,
                latency_s=comp.latency_s,
                provider=comp.provider,
                model=comp.model,
                finish_reason=comp.finish_reason,
                input_tokens=comp.input_tokens,
                output_tokens=comp.output_tokens,
                cache_read_tokens=comp.cache_read_tokens,
            )
        )
        return comp


@dataclass(frozen=True)
class TokenLatency:
    """A replay latency from a call's token counts (ADR 0027):
    ``intercept_s + per_input_token_s * in + per_output_token_s * out``."""

    intercept_s: float
    per_input_token_s: float
    per_output_token_s: float

    @classmethod
    def load(cls, path: Path) -> TokenLatency:
        d = json.loads(path.read_text("utf-8"))
        if d.get("kind") != "linear_tokens":
            raise ValueError(f"{path}: not a linear_tokens latency profile")
        return cls(
            float(d["intercept_s"]), float(d["per_input_token_s"]), float(d["per_output_token_s"])
        )

    def __call__(self, call: RecordedCall) -> float:
        return (
            self.intercept_s
            + self.per_input_token_s * (call.input_tokens or 0)
            + self.per_output_token_s * (call.output_tokens or 0)
        )


class ReplayModel:
    """Serves the recording. Each call waits its recorded latency, or
    ``latency(call)`` when a profile is given (the served completion then
    reports that latency)."""

    def __init__(
        self,
        recording: Recording,
        sleep: Sleep = asyncio.sleep,
        latency: Callable[[RecordedCall], float] | None = None,
    ) -> None:
        self.recording = recording
        self.sleep = sleep
        self.latency = latency
        self.i = 0
        self.hashes: list[str] = []

    async def query(self, messages: Sequence[Message]) -> Completion:
        if self.i >= len(self.recording.calls):
            raise ReplayExhausted(f"recording has {len(self.recording.calls)} calls")
        c = self.recording.calls[self.i]
        h = request_hash(messages)
        self.hashes.append(h)
        if h != c.request_hash:
            raise ReplayMismatch(
                f"step {self.i}: prompt hash {h[:12]} != recorded {c.request_hash[:12]}"
            )
        self.i += 1
        if self.latency is None:
            await self.sleep(c.latency_s)
            return c.completion()
        lat = self.latency(c)
        await self.sleep(lat)
        return replace(c.completion(), latency_s=lat)
