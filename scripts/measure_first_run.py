"""Time `lookahead profile` as a first run in a fresh process (PRD 6, 14.2).

Builds throwaway Claude homes from the committed redacted fixtures:

* ``fixture``: the 3 redacted real sessions as they are;
* ``500 sessions``: the same 3 files copied round-robin under 500 new session
  file names (each copy ingests as its own session).

Each case runs ``python -m lookahead.ui.cli profile`` in a new process with
``CLAUDE_CONFIG_DIR`` and ``LOOKAHEAD_HOME`` pointing at temp dirs, so start-up,
imports, ingest, profiling and writing ``report.html`` are all included.

Usage: uv run python scripts/measure_first_run.py [--runs 3] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "claude_code" / "projects"
BUDGET_S = 60.0


def build_home(dst: Path, n_sessions: int | None) -> int:
    proj = dst / "projects"
    if n_sessions is None:
        shutil.copytree(FIX, proj)
        return len(list(proj.rglob("*.jsonl")))
    srcs = sorted(FIX.rglob("*.jsonl"))
    rng = uuid.UUID(int=0)
    for i in range(n_sessions):
        src = srcs[i % len(srcs)]
        d = proj / f"-copy-project-{i % 20}"
        d.mkdir(parents=True, exist_ok=True)
        name = uuid.uuid5(rng, str(i))
        shutil.copyfile(src, d / f"{name}.jsonl")
    return n_sessions


def run(home: Path, la_home: Path) -> tuple[float, dict[str, object]]:
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(home), "LOOKAHEAD_HOME": str(la_home)}
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "lookahead.ui.cli", "profile"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    elapsed = time.monotonic() - t0
    assert proc.returncode == 0
    prof = json.loads((la_home / "profile.json").read_text())
    return elapsed, prof["inputs"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "results" / "day4_first_run.json")
    a = ap.parse_args()
    cases = []
    for label, n in [("fixture (3 redacted sessions)", None), ("500 sessions", 500)]:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "claude"
            files = build_home(home, n)
            size = sum(p.stat().st_size for p in home.rglob("*.jsonl"))
            times = []
            inputs: dict[str, object] = {}
            for i in range(a.runs):
                la = Path(tmp) / f"lookahead-{i}"
                t, inputs = run(home, la)
                times.append(t)
            cases.append(
                {
                    "case": label,
                    "files": files,
                    "bytes": size,
                    "sessions_profiled": inputs["sessions"],
                    "runs": a.runs,
                    "median_s": round(statistics.median(times), 3),
                    "max_s": round(max(times), 3),
                    "under_budget": max(times) < BUDGET_S,
                }
            )
    result = {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "budget_s": BUDGET_S,
        "machine": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "cases": cases,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, indent=2) + "\n")
    print("| case | files | MB | sessions | runs | median s | max s | < 60 s |")
    print("|---|---|---|---|---|---|---|---|")
    for c in cases:
        print(
            f"| {c['case']} | {c['files']} | {c['bytes'] / 1e6:.1f} | {c['sessions_profiled']} | "
            f"{c['runs']} | {c['median_s']} | {c['max_s']} | {c['under_budget']} |"
        )
    print(f"-> {a.out}")


if __name__ == "__main__":
    main()
