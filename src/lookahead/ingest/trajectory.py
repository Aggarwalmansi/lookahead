"""Shared builder: untimed agent trajectories -> LTF sessions (PRD 5.3).

Dataset adapters (``nebius_swe_agent``, ``open_swe_traces``) parse their rows
into :class:`RawTurn` lists; :func:`build_session` turns them into a validated
:class:`~lookahead.ltf.schema.Session` with ``timing_quality = none``.

Privacy is the same as for local logs (ADR 0002): tool outputs become size,
sha256, an estimated token count and small derived features; the initial
prompt becomes a size + hash event; content-bearing arguments are digested by
:func:`~lookahead.ltf.canonical.canonical_json`.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from pydantic import JsonValue

from lookahead.ingest.claude_code_logs import output_features
from lookahead.ltf.canonical import args_key, canonical_json, sha256_hex
from lookahead.ltf.schema import (
    Event,
    EventKind,
    LLMCall,
    Outcome,
    Session,
    Source,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)
from lookahead.ltf.vocab import ToolMapping

Mapper = Callable[[str, JsonValue], ToolMapping]


@dataclass
class RawCall:
    call_id: str
    tool_raw: str
    args: JsonValue
    #: Tool output text; ``None`` = no result seen in the trajectory.
    output: str | None = None
    #: Status if the source says so; ``None`` = no signal (recorded as ``ok``).
    status: ToolStatus | None = None
    #: Where ``status`` came from (``exit_code``, ``returncode``, ...).
    status_source: str = "none"
    args_parse_error: bool = False


@dataclass
class RawTurn:
    calls: list[RawCall] = field(default_factory=list)
    stop_reason: str | None = None
    #: The model produced text we could not parse into an action.
    no_action: bool = False


@dataclass
class TrajectoryInfo:
    session_id: str
    source: Source
    agent: str
    model: str | None
    repo_id: str
    task_id: str | None
    outcome: Outcome
    licence: str
    repo_root: str | None
    prompt: str | None = None
    meta: dict[str, JsonValue] = field(default_factory=dict)


def tool_call(
    raw: RawCall,
    step_idx: int,
    mapper: Mapper,
    repo_root: str | None,
    volatile: Mapping[str, frozenset[str]],
) -> ToolCall:
    mapping = mapper(raw.tool_raw, raw.args)
    args_c = canonical_json(
        raw.args, repo_root=repo_root, extra_volatile=volatile.get(raw.tool_raw, frozenset())
    )
    feats: dict[str, JsonValue] = {}
    out_bytes = out_tok = None
    out_sha = None
    if raw.output is None:
        status = ToolStatus.CANCELLED
        feats["result_missing"] = True
    else:
        data = raw.output.encode("utf-8")
        out_bytes, out_sha = len(data), sha256_hex(data)
        out_tok = math.ceil(len(data) / 4)
        feats.update(output_features(raw.output, repo_root))
        status = raw.status or ToolStatus.OK
        feats["status_source"] = raw.status_source
    if raw.args_parse_error:
        feats["args_parse_error"] = True
    return ToolCall(
        call_id=raw.call_id,
        step_idx=step_idx,
        batch_idx=0,
        tool_raw=raw.tool_raw,
        tool=mapping.tool,
        server=mapping.server,
        args_canonical=args_c,
        args_key=args_key(mapping.tool.value, args_c),
        effect=mapping.effect,
        status=status,
        output_bytes=out_bytes,
        output_sha256=out_sha,
        output_tokens_est=out_tok,
        output_features=feats,
    )


def build_session(
    info: TrajectoryInfo,
    turns: list[RawTurn],
    mapper: Mapper,
    volatile: Mapping[str, frozenset[str]] | None = None,
) -> Session:
    """Assemble an untimed LTF session. One step per model turn; all calls of
    a turn share ``batch_idx`` 0 (they were emitted together)."""
    vol = volatile or {}
    steps: list[Step] = []
    for i, turn in enumerate(turns):
        steps.append(
            Step(
                step_idx=i,
                llm_call=LLMCall(step_idx=i, model=info.model, stop_reason=turn.stop_reason),
                tool_calls=[tool_call(c, i, mapper, info.repo_root, vol) for c in turn.calls],
            )
        )
    events: list[Event] = []
    if info.prompt is not None:
        data = info.prompt.encode("utf-8")
        events.append(
            Event(
                kind=EventKind.USER_PROMPT,
                data={"bytes": len(data), "sha256": sha256_hex(data), "step_idx": 0},
            )
        )
    return Session(
        session_id=info.session_id,
        source=info.source,
        agent=info.agent,
        model=info.model,
        repo_id=info.repo_id,
        task_id=info.task_id,
        outcome=info.outcome,
        timing_quality=TimingQuality.NONE,
        licence=info.licence,
        meta=info.meta,
        steps=steps,
        events=events,
    )
