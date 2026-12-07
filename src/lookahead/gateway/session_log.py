"""Per-session LTF trace and metrics snapshot of the gateway (PRD 9.8, 10.6, 14.4).

Every call through the gateway is appended to
``~/.lookahead/sessions/<id>.ltf.jsonl`` as one LTF step with one tool call
(source ``lookahead_gateway``, ``timing_quality`` ``exact``), carrying its
speculation outcome. As everywhere in LTF, only canonical arguments (content
fields replaced by digests), sizes, hashes and derived features are
stored, never contents. ``<id>.metrics.json`` is rewritten after every call
for ``lookahead top``, and ``latest`` names the current session.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lookahead.engine.metrics import Metrics
from lookahead.engine.types import BUILTIN_CANONICAL, BUILTIN_SERVER, ToolCall, ToolResult
from lookahead.ingest.claude_code_logs import output_features
from lookahead.ltf.canonical import args_key, canonical_json, make_repo_id
from lookahead.ltf.io import LTFWriter
from lookahead.ltf.schema import (
    CanonicalTool,
    Effect,
    SessionHeader,
    Source,
    SpecInfo,
    SpecOutcome,
    Step,
    TimingQuality,
    ToolStatus,
)
from lookahead.ltf.schema import ToolCall as LTFToolCall
from lookahead.ltf.vocab import classify_mcp

OUTCOMES = {
    "hit": SpecOutcome.HIT,
    "partial": SpecOutcome.PARTIAL,
    "miss": SpecOutcome.MISS,
    "fail_open": SpecOutcome.NOT_ELIGIBLE,
}


def _text(r: ToolResult) -> str:
    if isinstance(r.content, str):
        return r.content
    if isinstance(r.content, dict):
        return "\n".join(
            str(b.get("text", "")) for b in r.content.get("content", []) if isinstance(b, dict)
        )
    return ""


class SessionLog:
    def __init__(self, directory: Path, project: Path, client: str = "unknown") -> None:
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        self.project = project.resolve()
        self.session_id = str(uuid.uuid4())
        self.path = self.dir / f"{self.session_id}.ltf.jsonl"
        self.metrics_path = self.dir / f"{self.session_id}.metrics.json"
        self.header = SessionHeader(
            session_id=self.session_id,
            source=Source.LOOKAHEAD_GATEWAY,
            agent=client,
            repo_id=make_repo_id(str(self.project)),
            started_at=datetime.now(UTC),
            timing_quality=TimingQuality.EXACT,
        )
        self.writer = LTFWriter(self.path)
        self.writer.begin(self.header)
        self.writer._fh.flush()  # a gateway that makes no calls still leaves its header
        self.t0 = time.monotonic()
        self.step = 0
        (self.dir / "latest").write_text(self.session_id + "\n")

    def record(
        self,
        call: ToolCall,
        result: ToolResult,
        outcome: str,
        effect: Effect,
        t_start: float,
        t_end: float,
        saved_s: float | None = None,
    ) -> None:
        root = str(self.project)
        args = canonical_json(call.args, root)
        if call.server == BUILTIN_SERVER:
            tool = CanonicalTool(BUILTIN_CANONICAL.get(call.tool, "other"))
            raw = call.tool
        else:
            raw = f"mcp__{call.server}__{call.tool}"
            tool = classify_mcp(raw)[1]
        text = _text(result)
        tc = LTFToolCall(
            call_id=f"g{self.step}",
            step_idx=self.step,
            tool_raw=raw,
            tool=tool,
            server=call.server,
            args_canonical=args,
            args_key=args_key(tool.value, args),
            effect=effect,
            t_issue=round(t_start - self.t0, 6),
            t_start=round(t_start - self.t0, 6),
            t_end=round(max(t_end, t_start) - self.t0, 6),
            status=ToolStatus.OK if result.ok else ToolStatus.ERROR,
            output_bytes=result.nbytes,
            output_sha256=hashlib.sha256(text.encode()).hexdigest(),
            output_features=output_features(text, root),
            spec=SpecInfo(outcome=OUTCOMES.get(outcome, SpecOutcome.MISS), saved_s=saved_s),
        )
        self.writer.step(self.session_id, Step(step_idx=self.step, tool_calls=[tc]))
        self.writer._fh.flush()
        self.step += 1

    def snapshot(self, metrics: Metrics, extra: dict[str, Any]) -> None:
        data = {"session_id": self.session_id, "updated": time.time(),
                "metrics": metrics.to_json(), **extra}  # fmt: skip
        tmp = self.metrics_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, self.metrics_path)

    def close(self) -> None:
        self.header = self.header.model_copy(update={"ended_at": datetime.now(UTC)})
        self.writer.end(self.header)
        self.writer.close()
