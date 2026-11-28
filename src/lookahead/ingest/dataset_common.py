"""Shared plumbing for the public-dataset ingesters (PRD 5.3).

Raw samples are local Parquet files written by
:mod:`lookahead.ingest.hf_download`: the dataset's own columns (projected)
plus two provenance columns, ``_file`` (path inside the dataset repo) and
``_row`` (row index in that file), so a session id is stable across re-ingest
of the same revision.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from pydantic import JsonValue

from lookahead.clock import Clock, MonotonicClock
from lookahead.log import get_logger
from lookahead.ltf.canonical import make_repo_id, make_session_id
from lookahead.ltf.io import LTFWriter
from lookahead.ltf.schema import Session

log = get_logger(__name__)

PROVENANCE_FILE = "_file"
PROVENANCE_ROW = "_row"
PROVENANCE_REVISION = "_revision"


@dataclass
class DatasetIngestStats:
    rows: int = 0
    sessions: int = 0
    rows_failed: int = 0
    steps: int = 0
    tool_calls: int = 0
    missing_results: int = 0
    unmatched_results: int = 0
    no_action_turns: int = 0
    args_parse_errors: int = 0
    unknown_tools: Counter[str] = field(default_factory=Counter)
    errors: Counter[str] = field(default_factory=Counter)
    repos: set[str] = field(default_factory=set)
    elapsed_s: float = 0.0

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "rows": self.rows,
            "sessions": self.sessions,
            "rows_failed": self.rows_failed,
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "missing_results": self.missing_results,
            "unmatched_results": self.unmatched_results,
            "no_action_turns": self.no_action_turns,
            "args_parse_errors": self.args_parse_errors,
            "unknown_tools": dict(self.unknown_tools.most_common()),
            "errors": dict(self.errors.most_common()),
            "repos": len(self.repos),
            "elapsed_s": round(self.elapsed_s, 3),
        }


#: Parse one raw row into a session; may update ``stats`` counters.
RowParser = Callable[[dict[str, Any], DatasetIngestStats], Session]


def github_repo_id(owner_repo: str) -> str:
    """Repo identity shared by every source: ``github:<owner>/<repo>``, lower
    case. The same GitHub repo in two datasets gets the same ``repo_id``, so
    repo-level splits stay leak-free across datasets."""
    return make_repo_id("github:" + owner_repo.strip().strip("/").lower())


def dataset_session_id(dataset: str, revision: str, file: str, row: int) -> str:
    return make_session_id(f"hf://datasets/{dataset}@{revision}/{file}", str(row))


def iter_parquet_rows(path: str | Path, batch_size: int = 64) -> Iterator[dict[str, Any]]:
    pf = pq.ParquetFile(path)
    for batch in pf.iter_batches(batch_size=batch_size):
        yield from batch.to_pylist()


def raw_files(raw_dir: str | Path) -> list[Path]:
    return sorted(Path(raw_dir).rglob("*.parquet"))


def ingest_files(
    paths: Iterable[str | Path],
    out: str | Path,
    parse_row: RowParser,
    clock: Clock | None = None,
    limit: int | None = None,
) -> DatasetIngestStats:
    """Parse every row of ``paths`` and append the sessions to ``out`` (LTF
    JSONL, overwritten). A row that fails to parse is counted, never raised."""
    clk = clock or MonotonicClock()
    t0 = clk.monotonic()
    stats = DatasetIngestStats()
    out_p = Path(out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    if out_p.exists():
        out_p.unlink()
    with LTFWriter(out_p) as w:
        for path in paths:
            for row in iter_parquet_rows(path):
                if limit is not None and stats.rows >= limit:
                    break
                stats.rows += 1
                try:
                    session = parse_row(row, stats)
                except Exception as exc:  # tolerant by contract
                    stats.rows_failed += 1
                    stats.errors[type(exc).__name__] += 1
                    continue
                w.session(session)
                stats.sessions += 1
                stats.steps += len(session.steps)
                stats.tool_calls += sum(len(s.tool_calls) for s in session.steps)
                stats.repos.add(session.repo_id)
    stats.elapsed_s = clk.monotonic() - t0
    log.info("dataset_ingest_done", out=str(out_p), **stats.to_json())
    return stats
