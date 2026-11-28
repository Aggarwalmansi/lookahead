"""LTF validation: schema plus semantic checks (``lookahead ltf validate``).

Schema checks come from :mod:`lookahead.ltf.schema`. Semantic checks added
here:

* every ``args_key`` equals ``args_key(tool, args_canonical)``;
* tool calls in a step are ordered by ``batch_idx``;
* ``timing_quality == none`` sessions carry no tool or LLM timestamps;
* sessions with ``timing_quality`` exact/approximate have ``started_at``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from lookahead.ltf.canonical import args_key
from lookahead.ltf.io import LTFReadError, read_sessions
from lookahead.ltf.schema import Session, TimingQuality


@dataclass
class ValidationReport:
    path: str
    sessions: int = 0
    steps: int = 0
    tool_calls: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_json(self) -> str:
        return json.dumps(
            {
                "path": self.path,
                "ok": self.ok,
                "sessions": self.sessions,
                "steps": self.steps,
                "tool_calls": self.tool_calls,
                "errors": self.errors,
            },
            indent=2,
        )


def check_session(s: Session) -> list[str]:
    """Semantic checks on a schema-valid session."""
    errs: list[str] = []
    for step in s.steps:
        last_batch = -1
        for tc in step.tool_calls:
            expected = args_key(tc.tool.value, tc.args_canonical)
            if tc.args_key != expected:
                errs.append(f"session {s.session_id} call {tc.call_id}: args_key mismatch")
            if tc.batch_idx < last_batch:
                errs.append(f"session {s.session_id} call {tc.call_id}: batch_idx out of order")
            last_batch = tc.batch_idx
            if s.timing_quality == TimingQuality.NONE and any(
                t is not None for t in (tc.t_issue, tc.t_start, tc.t_end)
            ):
                errs.append(
                    f"session {s.session_id} call {tc.call_id}: timestamps on timing_quality=none"
                )
        llm = step.llm_call
        if (
            llm is not None
            and s.timing_quality == TimingQuality.NONE
            and any(t is not None for t in (llm.t_request, llm.t_first_token, llm.t_end))
        ):
            errs.append(
                f"session {s.session_id} step {step.step_idx}: timestamps on timing_quality=none"
            )
    if s.timing_quality != TimingQuality.NONE and s.started_at is None:
        errs.append(f"session {s.session_id}: timed session without started_at")
    return errs


def validate_file(path: str | Path) -> ValidationReport:
    report = ValidationReport(path=str(path))
    try:
        sessions = read_sessions(path)
    except (LTFReadError, ValidationError, OSError) as e:
        report.errors.append(str(e))
        return report
    for s in sessions:
        report.sessions += 1
        report.steps += len(s.steps)
        report.tool_calls += sum(len(st.tool_calls) for st in s.steps)
        report.errors.extend(check_session(s))
    return report
