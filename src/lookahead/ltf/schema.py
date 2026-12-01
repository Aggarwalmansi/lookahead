"""Lookahead Trace Format (LTF) v1 schema (PRD Section 4).

A :class:`Session` is an ordered list of :class:`Step` s. Each step holds one
:class:`LLMCall` and the :class:`ToolCall` s it emitted. Session-level timeline
items are :class:`Event` s. Times inside a session are floats in seconds,
relative to ``Session.started_at``; ``None`` means unknown.

Privacy by default (ADR 0002): no file contents, prompts or tool outputs are
stored, only hashes, sizes, token counts and small derived features.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

LTF_VERSION: Literal["1.0"] = "1.0"

Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
NonNegInt = Annotated[int, Field(ge=0)]
NonNegFloat = Annotated[float, Field(ge=0.0)]
Probability = Annotated[float, Field(ge=0.0, le=1.0)]


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        validate_assignment=True,
        use_enum_values=False,
    )


class Source(StrEnum):
    CLAUDE_CODE_LOG = "claude_code_log"
    CLAUDE_CODE_HOOK = "claude_code_hook"
    NEBIUS_SWE_AGENT = "nebius_swe_agent"
    OPEN_SWE_TRACES = "open_swe_traces"
    MINI_SWE_AGENT_LIVE = "mini_swe_agent_live"
    SIMULATED = "simulated"
    LOOKAHEAD_GATEWAY = "lookahead_gateway"  # live calls through the MCP gateway (day 10)


class Outcome(StrEnum):
    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    UNKNOWN = "unknown"
    ABORTED = "aborted"


class TimingQuality(StrEnum):
    EXACT = "exact"
    APPROXIMATE = "approximate"
    NONE = "none"


class ToolStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    DENIED = "denied"


class Effect(StrEnum):
    """Effect class recorded at ingest (PRD Section 7.1).

    Policy order is E0 < E1 < E2 < E3 < E4 < E5 = UNKNOWN. The lattice logic
    itself lives in ``lookahead.effects.lattice`` (day 8); this enum is only
    the serialised label.
    """

    LOCAL_READ = "E0_LOCAL_READ"
    HERMETIC_COMPUTE = "E1_HERMETIC_COMPUTE"
    NET_READ_TRUSTED = "E2_NET_READ_TRUSTED"
    NET_READ_UNTRUSTED = "E3_NET_READ_UNTRUSTED"
    LOCAL_WRITE = "E4_LOCAL_WRITE"
    EXTERNAL_EFFECT = "E5_EXTERNAL_EFFECT"
    UNKNOWN = "UNKNOWN"


class CanonicalTool(StrEnum):
    """Canonical tool vocabulary (PRD Section 4)."""

    READ_FILE = "read_file"
    LIST_DIR = "list_dir"
    SEARCH_TEXT = "search_text"
    SEARCH_FILES = "search_files"
    EDIT_FILE = "edit_file"
    WRITE_FILE = "write_file"
    RUN_TESTS = "run_tests"
    RUN_BUILD = "run_build"
    RUN_LINT = "run_lint"
    RUN_SHELL_READ = "run_shell_read"
    RUN_SHELL_WRITE = "run_shell_write"
    GIT_READ = "git_read"
    GIT_WRITE = "git_write"
    WEB_FETCH = "web_fetch"
    WEB_SEARCH = "web_search"
    MCP_READ = "mcp_read"
    MCP_WRITE = "mcp_write"
    TODO = "todo"
    SUBAGENT = "subagent"
    SUBMIT = "submit"
    OTHER = "other"


class SegmentKind(StrEnum):
    SYSTEM = "system"
    TOOLS = "tools"
    HISTORY = "history"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL_RESULT = "tool_result"
    OTHER = "other"


class SpecOutcome(StrEnum):
    HIT = "hit"
    PARTIAL = "partial"
    MISS = "miss"
    SQUASH = "squash"
    NOT_ELIGIBLE = "not_eligible"


class EventKind(StrEnum):
    USER_PROMPT = "user_prompt"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_DECISION = "permission_decision"
    COMPACTION = "compaction"
    SESSION_START = "session_start"
    SESSION_END = "session_end"
    SUBAGENT_START = "subagent_start"
    SUBAGENT_STOP = "subagent_stop"


def _check_interval(start: float | None, end: float | None, what: str) -> None:
    if start is not None and end is not None and end < start:
        raise ValueError(f"{what}: end ({end}) is before start ({start})")


class PromptSegment(_Model):
    """One segment of a prompt, stored as a hash (never content)."""

    kind: SegmentKind
    sha256: Sha256Hex
    tokens_est: NonNegInt | None = None
    bytes: NonNegInt | None = None


class SpecInfo(_Model):
    """Speculation outcome for one real tool call."""

    outcome: SpecOutcome
    predicted_p: Probability | None = None
    saved_s: NonNegFloat | None = None
    wasted_cpu_s: NonNegFloat | None = None
    squash_reason: str | None = None


class LLMCall(_Model):
    step_idx: NonNegInt
    t_request: float | None = None
    t_first_token: float | None = None
    t_end: float | None = None
    input_tokens: NonNegInt | None = None
    cache_read_tokens: NonNegInt | None = None
    cache_write_tokens: NonNegInt | None = None
    #: Part of ``cache_write_tokens`` written with a 1-hour TTL (Anthropic
    #: ``cache_creation.ephemeral_1h_input_tokens``); the rest used the default TTL.
    cache_write_1h_tokens: NonNegInt | None = None
    output_tokens: NonNegInt | None = None
    cost_usd: NonNegFloat | None = None
    pricing_version: str | None = None
    model: str | None = None
    prompt_segments: list[PromptSegment] = Field(default_factory=list)
    stop_reason: str | None = None

    @model_validator(mode="after")
    def _times(self) -> Self:
        if self.cache_write_1h_tokens is not None and self.cache_write_1h_tokens > (
            self.cache_write_tokens or 0
        ):
            raise ValueError("cache_write_1h_tokens exceeds cache_write_tokens")
        _check_interval(self.t_request, self.t_first_token, "llm t_request..t_first_token")
        _check_interval(self.t_first_token, self.t_end, "llm t_first_token..t_end")
        _check_interval(self.t_request, self.t_end, "llm t_request..t_end")
        return self


class ToolCall(_Model):
    call_id: Annotated[str, Field(min_length=1)]
    step_idx: NonNegInt
    batch_idx: NonNegInt = 0
    tool_raw: str
    tool: CanonicalTool
    server: str = "builtin"
    args_canonical: JsonValue
    args_key: Sha256Hex
    effect: Effect = Effect.UNKNOWN
    t_issue: float | None = None
    t_start: float | None = None
    t_end: float | None = None
    wait_human_s: NonNegFloat = 0.0
    status: ToolStatus
    output_bytes: NonNegInt | None = None
    output_sha256: Sha256Hex | None = None
    output_tokens_est: NonNegInt | None = None
    output_features: dict[str, JsonValue] = Field(default_factory=dict)
    spec: SpecInfo | None = None

    @model_validator(mode="after")
    def _times(self) -> Self:
        _check_interval(self.t_issue, self.t_start, "tool t_issue..t_start")
        _check_interval(self.t_start, self.t_end, "tool t_start..t_end")
        _check_interval(self.t_issue, self.t_end, "tool t_issue..t_end")
        return self


class Step(_Model):
    step_idx: NonNegInt
    llm_call: LLMCall | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.llm_call is not None and self.llm_call.step_idx != self.step_idx:
            raise ValueError("llm_call.step_idx does not match step_idx")
        for tc in self.tool_calls:
            if tc.step_idx != self.step_idx:
                raise ValueError(f"tool call {tc.call_id} step_idx does not match step_idx")
        return self


class Event(_Model):
    kind: EventKind
    t: float | None = None
    call_id: str | None = None
    data: dict[str, JsonValue] = Field(default_factory=dict)


class SessionHeader(_Model):
    """Everything about a session except its steps and events."""

    ltf_version: Literal["1.0"] = LTF_VERSION
    session_id: Annotated[str, Field(min_length=1)]
    source: Source
    agent: str
    agent_version: str | None = None
    model: str | None = None
    provider: str | None = None
    repo_id: str
    task_id: str | None = None
    parent_session_id: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    outcome: Outcome = Outcome.UNKNOWN
    timing_quality: TimingQuality
    licence: str | None = None
    meta: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("started_at", "ended_at")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if v.tzinfo is None or v.utcoffset() is None:
            raise ValueError("datetimes must be timezone-aware")
        return v.astimezone(UTC)

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.started_at and self.ended_at and self.ended_at < self.started_at:
            raise ValueError("ended_at is before started_at")
        return self


class Session(SessionHeader):
    steps: list[Step] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)

    @model_validator(mode="after")
    def _steps(self) -> Self:
        seen: set[str] = set()
        for i, step in enumerate(self.steps):
            if step.step_idx != i:
                raise ValueError(
                    f"steps must be 0-based and contiguous: got {step.step_idx} at {i}"
                )
            for tc in step.tool_calls:
                if tc.call_id in seen:
                    raise ValueError(f"duplicate call_id {tc.call_id}")
                seen.add(tc.call_id)
        return self

    def header(self) -> SessionHeader:
        data = self.model_dump(exclude={"steps", "events"})
        return SessionHeader.model_validate(data)

    def tool_calls(self) -> list[ToolCall]:
        return [tc for step in self.steps for tc in step.tool_calls]
