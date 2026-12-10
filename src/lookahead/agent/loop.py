"""The reference agent loop (adapted from mini-swe-agent ``DefaultAgent``;
MIT, see ``NOTICE.md``). PRD 13.1, 5.4.

Each step:
1. queries the model with the whole message history;
2. parses exactly one fenced bash action (otherwise a format-error
   message, and after three in a row the run exits);
3. executes it through an :class:`~lookahead.agent.env.Environment`;
4. appends the observation.

``echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`` ends the run.

The run is written as an LTF session (source ``mini_swe_agent_live``):
- exact timing for every LLM call and command;
- ``prompt_segments`` as hashes of every message;
- the speculation outcome of every command.

The run also returns the hash of every prompt, which is what record and
replay compare across configurations.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from lookahead.agent import prompts
from lookahead.agent.env import Environment, ExecResult
from lookahead.agent.llm import Message
from lookahead.agent.record_replay import Model, request_hash
from lookahead.clock import Clock, MonotonicClock
from lookahead.ingest.claude_code_logs import output_features
from lookahead.ltf.canonical import args_key, canonical_json, sha256_hex
from lookahead.ltf.schema import (
    LLMCall,
    Outcome,
    PromptSegment,
    SegmentKind,
    Session,
    Source,
    SpecInfo,
    SpecOutcome,
    Step,
    TimingQuality,
    ToolCall,
    ToolStatus,
)
from lookahead.ltf.vocab import classify_shell as vocab_shell

AGENT = "mini-swe-agent"
AGENT_VERSION = "2.4.6-lookahead"
SPECULABLE = frozenset({"E0_LOCAL_READ", "E1_HERMETIC_COMPUTE"})


@dataclass(frozen=True)
class AgentConfig:
    step_limit: int = 40
    max_consecutive_format_errors: int = 3
    #: Cut each reply after its first action block (``prompts.first_action_only``).
    #: A recording stores it in its meta, and replays must use the same value.
    first_action_only: bool = False


@dataclass
class AgentResult:
    exit_status: str  # Submitted, LimitsExceeded, RepeatedFormatError
    submission: str
    prompt_hashes: list[str]
    session: Session
    outcomes: dict[str, int] = field(default_factory=dict)


def _segment(i: int, m: Message) -> PromptSegment:
    role = m["role"]
    if role == "system":
        kind = SegmentKind.SYSTEM
    elif role == "assistant":
        kind = SegmentKind.ASSISTANT
    elif i == 1:
        kind = SegmentKind.USER
    else:
        kind = SegmentKind.TOOL_RESULT
    data = m["content"].encode()
    return PromptSegment(
        kind=kind, sha256=sha256_hex(data), bytes=len(data), tokens_est=len(data) // 4
    )


_SPEC = {"hit": SpecOutcome.HIT, "partial": SpecOutcome.PARTIAL, "miss": SpecOutcome.MISS}


def _tool_call(
    step: int, cmd: str, r: ExecResult, t_issue: float, t0: float, root: str
) -> ToolCall:
    args = canonical_json({"command": cmd}, root)
    tool = vocab_shell(cmd).tool
    out = r.output.encode()
    if r.returncode is None:
        status = ToolStatus.TIMEOUT
    else:
        status = ToolStatus.OK if r.returncode == 0 else ToolStatus.ERROR
    spec: SpecInfo | None = None
    if r.outcome != "off":
        oc = _SPEC.get(r.outcome, SpecOutcome.MISS)
        if oc is SpecOutcome.MISS and r.effect.value not in SPECULABLE:
            oc = SpecOutcome.NOT_ELIGIBLE
        spec = SpecInfo(outcome=oc)
    return ToolCall(
        call_id=f"s{step}",
        step_idx=step,
        tool_raw="bash",
        tool=tool,
        server="builtin",
        args_canonical=args,
        args_key=args_key(tool.value, args),
        effect=r.effect,
        t_issue=t_issue - t0,
        t_start=r.t_start - t0,
        t_end=r.t_end - t0,
        status=status,
        output_bytes=len(out),
        output_sha256=sha256_hex(out),
        output_tokens_est=len(out) // 4,
        output_features=output_features(r.output, root),
        spec=spec,
    )


class Agent:
    def __init__(
        self,
        model: Model,
        env: Environment,
        *,
        repo_root: str,
        task_id: str,
        repo_id: str,
        config: AgentConfig | None = None,
        clock: Clock | None = None,
        meta: Mapping[str, Any] | None = None,
        session_id: str | None = None,
        uname: tuple[str, str, str] | None = None,
    ) -> None:
        self.model = model
        self.env = env
        self.root = repo_root
        self.task_id = task_id
        self.repo_id = repo_id
        self.config = config or AgentConfig()
        self.clock = clock or MonotonicClock()
        self.meta = dict(meta or {})
        self.session_id = session_id or str(uuid.uuid4())
        self.uname = uname

    async def run(self, task: str) -> AgentResult:
        c = self.config
        sysname, release, machine = self.uname or (None, None, None)
        messages: list[Message] = [
            {"role": "system", "content": prompts.SYSTEM},
            {"role": "user", "content": prompts.instance(task, sysname, release, machine)},
        ]
        started = datetime.now(UTC)
        t0 = self.clock.monotonic()
        steps: list[Step] = []
        hashes: list[str] = []
        outcomes: dict[str, int] = {}
        fmt_errors = 0
        exit_status, submission = "LimitsExceeded", ""
        provider = model_name = None
        while len(steps) < c.step_limit:
            i = len(steps)
            hashes.append(request_hash(messages))
            segs = [_segment(j, m) for j, m in enumerate(messages)]
            t_req = self.clock.monotonic()
            comp = await self.model.query(messages)
            t_end = self.clock.monotonic()
            # Client-side rate-limit waits are not LLM time: the call took latency_s.
            t_req = max(t_req, t_end - comp.latency_s)
            provider, model_name = comp.provider, comp.model
            llm = LLMCall(
                step_idx=i,
                t_request=t_req - t0,
                t_end=t_end - t0,
                input_tokens=comp.input_tokens,
                output_tokens=comp.output_tokens,
                cache_read_tokens=comp.cache_read_tokens,
                model=comp.model,
                prompt_segments=segs,
                stop_reason=comp.finish_reason,
            )
            text = prompts.first_action_only(comp.text) if c.first_action_only else comp.text
            messages.append({"role": "assistant", "content": text})
            actions = prompts.parse_actions(text)
            if len(actions) != 1:
                steps.append(Step(step_idx=i, llm_call=llm))
                fmt_errors += 1
                if 0 < c.max_consecutive_format_errors <= fmt_errors:
                    exit_status = "RepeatedFormatError"
                    break
                err = "No action found." if not actions else "Found more than one action."
                messages.append(
                    {
                        "role": "user",
                        "content": prompts.FORMAT_ERROR.format(error=err, n=len(actions)),
                    }
                )
                continue
            fmt_errors = 0
            cmd = actions[0]
            t_issue = self.clock.monotonic()
            r = await self.env.execute(cmd)
            outcomes[r.outcome] = outcomes.get(r.outcome, 0) + 1
            tc = _tool_call(i, cmd, r, t_issue, t0, self.root)
            steps.append(Step(step_idx=i, llm_call=llm, tool_calls=[tc]))
            if prompts.is_submission(r.returncode, r.output):
                exit_status = "Submitted"
                submission = "".join(r.output.lstrip().splitlines(keepends=True)[1:])
                break
            messages.append(
                {"role": "user", "content": prompts.observation(r.returncode, r.output)}
            )
        session = Session(
            session_id=self.session_id,
            source=Source.MINI_SWE_AGENT_LIVE,
            agent=AGENT,
            agent_version=AGENT_VERSION,
            model=model_name,
            provider=provider,
            repo_id=self.repo_id,
            task_id=self.task_id,
            started_at=started,
            ended_at=datetime.now(UTC),
            outcome=Outcome.UNKNOWN,
            timing_quality=TimingQuality.EXACT,
            meta={**self.meta, "exit_status": exit_status},
            steps=steps,
        )
        return AgentResult(exit_status, submission, hashes, session, outcomes)
