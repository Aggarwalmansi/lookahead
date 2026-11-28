"""Ingest the downloaded dataset samples, time them, build splits (PRD day 3).

Writes ``data/ltf/{nebius_swe_agent,open_swe_traces}.ltf.jsonl``, the split
files under ``data/splits/``, and ``data/results/day3_ingest.json`` with
elapsed time, counts, machine info and the zero-overlap check, which is where
every day-3 number in docs/PROGRESS.md comes from.

    uv run python scripts/ingest_datasets.py [--seed 0] [--extra-ltf data/ltf/claude_code.ltf.jsonl]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from lookahead import log
from lookahead.ingest import nebius_swe_agent, open_swe_traces
from lookahead.ingest.dataset_common import raw_files
from lookahead.ingest.splits import check_saved, make_splits
from lookahead.ltf.validate import validate_file

BUDGET_S = 600.0


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--extra-ltf",
        type=Path,
        action="append",
        default=[],
        help="More LTF files to include in the splits (e.g. local Claude Code).",
    )
    ap.add_argument("--skip-validate", action="store_true")
    args = ap.parse_args()
    log.configure()
    d = args.data_dir
    manifest = json.loads((d / "MANIFEST.json").read_text())
    jobs = [
        ("nebius", nebius_swe_agent, d / "ltf" / "nebius_swe_agent.ltf.jsonl"),
        ("open_swe", open_swe_traces, d / "ltf" / "open_swe_traces.ltf.jsonl"),
    ]
    results: dict[str, object] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
        "machine": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
        },
        "budget_s": BUDGET_S,
        "datasets": {},
    }
    ltfs: list[Path] = []
    for name, mod, out in jobs:
        rev = manifest["datasets"][name]["revision"]
        stats = mod.ingest(raw_files(d / "raw" / name), out, revision=rev)
        entry: dict[str, object] = {
            **stats.to_json(),
            "revision": rev,
            "ltf": str(out),
            "ltf_bytes": out.stat().st_size,
            "under_budget": stats.elapsed_s < BUDGET_S,
        }
        if not args.skip_validate:
            rep = validate_file(out)
            entry["validate_ok"] = rep.ok
            entry["validate_errors"] = rep.errors[:20]
        results["datasets"][name] = entry  # type: ignore[index]
        ltfs.append(out)
        print(
            f"{name}: {stats.sessions} sessions, {stats.tool_calls} tool calls, "
            f"{stats.elapsed_s:.1f} s (budget {BUDGET_S:.0f} s)"
        )
    split_inputs: list[str | Path] = [*ltfs, *args.extra_ltf]
    summary = make_splits(split_inputs, d / "splits", seed=args.seed)
    chk = check_saved(d / "splits", split_inputs)
    results["splits"] = {
        k: summary[k]
        for k in (
            "seed",
            "fractions",
            "n_repos",
            "n_sessions",
            "repos_per_split",
            "sessions_per_split",
        )
    }
    results["splits"]["zero_overlap"] = chk.ok  # type: ignore[index]
    results["splits"]["overlapping_repos"] = len(chk.overlapping_repos)  # type: ignore[index]
    out_p = d / "results" / "day3_ingest.json"
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(results, indent=2) + "\n")
    print(f"splits: {summary['repos_per_split']} repos, zero overlap = {chk.ok} -> {out_p}")


if __name__ == "__main__":
    main()
