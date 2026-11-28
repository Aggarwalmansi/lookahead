"""Compact LTF JSONL into Parquet tables (PRD Section 4, storage).

Two flat tables, written under ``out_dir/<source>/``:

* ``sessions.parquet``: one row per session header (meta as JSON text);
* ``tool_calls.parquet``: one row per tool call, joined with the session's
  ``source``, ``agent``, ``model`` and ``repo_id`` so analytics need no join.

The JSONL file stays the source of truth; Parquet is a derived, rebuildable
cache. No content is added: it holds exactly the LTF fields.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from lookahead.ltf.io import iter_records
from lookahead.ltf.schema import Session

SESSION_COLUMNS = (
    "session_id",
    "source",
    "agent",
    "model",
    "repo_id",
    "task_id",
    "outcome",
    "timing_quality",
    "licence",
    "n_steps",
    "n_tool_calls",
    "meta_json",
)
TOOL_CALL_COLUMNS = (
    "session_id",
    "source",
    "agent",
    "model",
    "repo_id",
    "step_idx",
    "batch_idx",
    "call_id",
    "tool_raw",
    "tool",
    "server",
    "args_key",
    "effect",
    "status",
    "t_issue",
    "t_start",
    "t_end",
    "wait_human_s",
    "output_bytes",
    "output_sha256",
    "output_tokens_est",
    "output_features_json",
)


def session_rows(sessions: Iterable[Session]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    srows: list[dict[str, Any]] = []
    crows: list[dict[str, Any]] = []
    for s in sessions:
        calls = s.tool_calls()
        srows.append(
            {
                "session_id": s.session_id,
                "source": s.source.value,
                "agent": s.agent,
                "model": s.model,
                "repo_id": s.repo_id,
                "task_id": s.task_id,
                "outcome": s.outcome.value,
                "timing_quality": s.timing_quality.value,
                "licence": s.licence,
                "n_steps": len(s.steps),
                "n_tool_calls": len(calls),
                "meta_json": json.dumps(s.meta, sort_keys=True),
            }
        )
        for c in calls:
            crows.append(
                {
                    "session_id": s.session_id,
                    "source": s.source.value,
                    "agent": s.agent,
                    "model": s.model,
                    "repo_id": s.repo_id,
                    "step_idx": c.step_idx,
                    "batch_idx": c.batch_idx,
                    "call_id": c.call_id,
                    "tool_raw": c.tool_raw,
                    "tool": c.tool.value,
                    "server": c.server,
                    "args_key": c.args_key,
                    "effect": c.effect.value,
                    "status": c.status.value,
                    "t_issue": c.t_issue,
                    "t_start": c.t_start,
                    "t_end": c.t_end,
                    "wait_human_s": c.wait_human_s,
                    "output_bytes": c.output_bytes,
                    "output_sha256": c.output_sha256,
                    "output_tokens_est": c.output_tokens_est,
                    "output_features_json": json.dumps(c.output_features, sort_keys=True),
                }
            )
    return srows, crows


_TYPES: dict[str, pa.DataType] = {
    "n_steps": pa.int64(),
    "n_tool_calls": pa.int64(),
    "step_idx": pa.int64(),
    "batch_idx": pa.int64(),
    "t_issue": pa.float64(),
    "t_start": pa.float64(),
    "t_end": pa.float64(),
    "wait_human_s": pa.float64(),
    "output_bytes": pa.int64(),
    "output_tokens_est": pa.int64(),
}


def _table(rows: list[dict[str, Any]], columns: tuple[str, ...]) -> pa.Table:
    schema = pa.schema([(c, _TYPES.get(c, pa.string())) for c in columns])
    return pa.Table.from_pylist(rows, schema=schema)


def _call_row(h: dict[str, Any], c: dict[str, Any]) -> dict[str, Any]:
    row = {k: c.get(k) for k in TOOL_CALL_COLUMNS if k in c}
    row.update(
        session_id=h["session_id"],
        source=h["source"],
        agent=h["agent"],
        model=h.get("model"),
        repo_id=h["repo_id"],
        output_features_json=json.dumps(c.get("output_features") or {}, sort_keys=True),
    )
    return row


class _Sink:
    def __init__(self, path: Path, columns: tuple[str, ...], batch: int) -> None:
        self.path, self.columns, self.batch = path, columns, batch
        self.rows: list[dict[str, Any]] = []
        self.writer: pq.ParquetWriter | None = None
        self.n = 0

    def add(self, row: dict[str, Any]) -> None:
        self.rows.append(row)
        if len(self.rows) >= self.batch:
            self.flush()

    def flush(self) -> None:
        t = _table(self.rows, self.columns)
        if self.writer is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.writer = pq.ParquetWriter(self.path, t.schema, compression="zstd")
        if self.rows:
            self.writer.write_table(t)
        self.n += len(self.rows)
        self.rows = []

    def close(self) -> None:
        self.flush()
        if self.writer is not None:
            self.writer.close()


def compact(ltf_path: str | Path, out_dir: str | Path, batch: int = 50_000) -> dict[str, int]:
    """Stream ``ltf_path`` into ``<out_dir>/<source>/{sessions,tool_calls}.parquet``.

    Equivalent to :func:`session_rows` over :func:`read_sessions` (tested), but
    in bounded memory: tool-call rows are written in batches.
    """
    headers: dict[str, dict[str, Any]] = {}
    n_steps: dict[str, int] = {}
    n_calls: dict[str, int] = {}
    sinks: dict[str, _Sink] = {}
    out = Path(out_dir)
    for _, rec in iter_records(ltf_path):
        kind = rec.get("record")
        if kind == "session":
            sid = rec["session_id"]
            headers[sid] = rec
            n_steps.setdefault(sid, 0)
            n_calls.setdefault(sid, 0)
        elif kind == "step":
            sid = rec["session_id"]
            h = headers[sid]
            n_steps[sid] += 1
            for c in rec.get("tool_calls") or []:
                n_calls[sid] += 1
                src = h["source"]
                if src not in sinks:
                    sinks[src] = _Sink(out / src / "tool_calls.parquet", TOOL_CALL_COLUMNS, batch)
                sinks[src].add(_call_row(h, c))
    for sink in sinks.values():
        sink.close()
    by_source: dict[str, list[dict[str, Any]]] = {}
    for sid, h in headers.items():
        by_source.setdefault(h["source"], []).append(
            {
                **{k: h.get(k) for k in SESSION_COLUMNS if k in h},
                "n_steps": n_steps[sid],
                "n_tool_calls": n_calls[sid],
                "meta_json": json.dumps(h.get("meta") or {}, sort_keys=True),
            }
        )
    for src, rows in by_source.items():
        d = out / src
        d.mkdir(parents=True, exist_ok=True)
        pq.write_table(_table(rows, SESSION_COLUMNS), d / "sessions.parquet", compression="zstd")
        if src not in sinks:
            pq.write_table(_table([], TOOL_CALL_COLUMNS), d / "tool_calls.parquet")
    return {"sessions": len(headers), "tool_calls": sum(s.n for s in sinks.values())}
