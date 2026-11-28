"""Build the measurement study (PRD 6.5): docs/study/study.md + figures.

Reads data on disk only:

* ``data/ltf/claude_code.ltf.jsonl``: the owner's Claude Code sessions, made by
  ``lookahead ingest claude-code`` (``make study`` refreshes it first);
* ``data/ltf/{nebius_swe_agent,open_swe_traces}.ltf.jsonl``: the dataset
  samples (``make data``), compacted to Parquet under ``data/ltf/parquet/``
  when the Parquet is missing or older than the LTF.

Writes ``docs/study/study.md``, ``docs/study/figures/*.svg``,
``docs/study/study.json`` and ``data/results/study.json`` (same numbers).

    uv run python scripts/build_study.py [--data-dir data] [--docs-dir docs/study]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from lookahead.cachelens.pricing import load_pricing
from lookahead.ltf.io import read_sessions
from lookahead.ltf.parquet import compact
from lookahead.profile.study import build_study, load_parquet_source, render

DATASETS = [
    ("nebius SWE-agent", "nebius_swe_agent"),
    ("Open-SWE", "open_swe_traces"),
]
TIMED_NAME = "Claude Code (owner, local)"


def git_commit() -> str:
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return sha + ("+dirty" if dirty else "")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--docs-dir", type=Path, default=Path("docs/study"))
    a = ap.parse_args()
    t0 = time.monotonic()
    ltf_dir = a.data_dir / "ltf"
    pq_dir = ltf_dir / "parquet"
    missing = [f for _, f in DATASETS if not (ltf_dir / f"{f}.ltf.jsonl").exists()]
    if missing:
        sys.exit(f"missing dataset LTF {missing}; run `make data` first (downloads ~700 MB)")
    for _, f in DATASETS:
        src = ltf_dir / f"{f}.ltf.jsonl"
        out = pq_dir / f / "tool_calls.parquet"
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            print(f"compacting {src} ...", flush=True)
            compact(src, pq_dir)
    datasets = [load_parquet_source(name, pq_dir / f) for name, f in DATASETS]
    cc = ltf_dir / "claude_code.ltf.jsonl"
    timed = read_sessions(cc) if cc.exists() else []
    manifest = a.data_dir / "MANIFEST.json"
    pricing = load_pricing()
    results_file = a.data_dir / "results" / "study.json"
    prov = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git_commit(),
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()
        if manifest.exists()
        else None,
        "pricing_version": pricing.label,
        "claude_code_ltf_sha256": hashlib.sha256(cc.read_bytes()).hexdigest()
        if cc.exists()
        else None,
        "machine": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "results_file": str(results_file),
    }
    res = build_study(timed, TIMED_NAME, datasets, pricing, prov)
    md = render(res, TIMED_NAME, a.docs_dir / "figures")
    a.docs_dir.mkdir(parents=True, exist_ok=True)
    (a.docs_dir / "study.md").write_text(md + "\n", encoding="utf-8")
    res.provenance["build_s"] = round(time.monotonic() - t0, 2)
    text = json.dumps(res.to_json(), indent=1, sort_keys=True) + "\n"
    results_file.parent.mkdir(parents=True, exist_ok=True)
    results_file.write_text(text, encoding="utf-8")
    (a.docs_dir / "study.json").write_text(text, encoding="utf-8")
    print(f"study built in {res.provenance['build_s']} s -> {a.docs_dir / 'study.md'}")
    for r in res.t1:
        print(f"  {r.source}: {r.sessions:,} sessions, {r.tool_calls:,} tool calls")


if __name__ == "__main__":
    main()
