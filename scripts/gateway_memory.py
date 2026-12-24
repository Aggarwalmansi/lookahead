"""Memory of the gateway's code with the predictor loaded, as physical footprint (macOS).

``ps`` resident memory is not repeatable on macOS: compressed pages leave it, so the same
code can read very differently between runs (docs/CORRECTIONS.md). ``footprint`` counts them.
Each sample is a fresh process that imports the gateway, loads the newest bundle and makes
``--steps`` predictions over a fixed synthetic session. Upstream servers are not included.

Writes ``data/results/gateway_footprint.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import statistics
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ("read_file", "search_text", "edit_file", "run_tests")


def footprint_mb() -> float:
    out = subprocess.run(
        ["footprint", "-p", str(os.getpid())], capture_output=True, text=True, check=True
    ).stdout
    m = re.search(r"Footprint:\s*([\d.]+)\s*(KB|MB|GB)", out)
    if m is None:
        raise RuntimeError("cannot parse footprint output")
    return float(m[1]) * {"KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}[m[2]]


def sample(bundle: Path, steps: int) -> dict[str, Any]:
    import lookahead.gateway.server  # noqa: F401  (what the gateway process imports)
    from lookahead.predict.events import CLASSES, END, Call
    from lookahead.predict.runtime import load_bundle

    base = footprint_mb()
    predictor = load_bundle(bundle).predictor()
    state = predictor.start("claude_code")
    tools = [t for t in TOOLS if t in CLASSES] or [c for c in CLASSES if c != END][:4]
    digest = hashlib.sha256()
    for i in range(steps):
        dist, cands = predictor.predict(state, "claude_code")
        digest.update(repr((dist, [(c.sig, c.p) for c in cands])).encode())
        tool = tools[(i * 7 + i // 3) % len(tools)]
        call = Call(
            tool=tool,
            tool_raw=tool,
            sig=f"s{i % 9}",
            args={},
            path=f"p{i % 5}",
            status="ok",
            test_failed=False,
            has_traceback=False,
            mentions=(),
            step=i,
            first_in_step=True,
        )
        predictor.update(state, call)
    return {
        "gateway_mb": base,
        "gateway_predictor_mb": footprint_mb(),
        "predictions_sha256": digest.hexdigest(),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--steps", type=int, default=400)
    ap.add_argument("--sample", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.sample is not None:
        sys.stdout.write(json.dumps(sample(args.sample, args.steps)) + "\n")
        return 0
    if platform.system() != "Darwin":
        sys.stderr.write("macOS only: needs `footprint`\n")
        return 2
    bundle = max((ROOT / "data" / "models").iterdir(), key=lambda p: p.stat().st_mtime)
    cmd = [sys.executable, __file__, "--sample", str(bundle), "--steps", str(args.steps)]
    runs = [
        json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
        for _ in range(args.runs)
    ]
    res = {
        "gateway_mb": statistics.median(r["gateway_mb"] for r in runs),
        "gateway_predictor_mb": statistics.median(r["gateway_predictor_mb"] for r in runs),
        "runs": runs,
        "provenance": {
            "script": "scripts/gateway_memory.py",
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "python": platform.python_version(),
            "machine": f"{platform.system()} {platform.machine()}",
            "bundle": bundle.name,
            "steps": args.steps,
        },
    }
    out = ROOT / "data" / "results" / "gateway_footprint.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=2) + "\n")
    sys.stdout.write(json.dumps({k: res[k] for k in ("gateway_mb", "gateway_predictor_mb")}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
