"""Fit the replay LLM-latency profile from cloud recordings on disk (ADR 0027).

``latency_s = a + b * input_tokens + c * output_tokens``, least squares over
every recorded call of the given recordings, each coefficient clipped at 0.
Writes ``src/lookahead/bench/replay_latency.json`` with the fit, its inputs
(file sha256s, models, call counts) and its residuals.

The workbench's day-13 recordings come from a local CPU model whose own
latency (minutes per step) no user would see. Replays instead wait the time
a fast hosted model took for the same token counts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "recordings",
        nargs="*",
        type=Path,
        default=sorted((ROOT / "data" / "bench" / "recordings").glob("*.rec.jsonl")),
    )
    ap.add_argument(
        "--out", type=Path, default=ROOT / "src" / "lookahead" / "bench" / "replay_latency.json"
    )
    args = ap.parse_args()
    rows: list[tuple[int, int, float]] = []
    inputs = []
    models: dict[str, int] = {}
    for path in args.recordings:
        n = 0
        for line in path.read_text().splitlines():
            d = json.loads(line)
            if d["record"] != "llm" or d.get("input_tokens") is None:
                continue
            rows.append(
                (int(d["input_tokens"]), int(d["output_tokens"] or 0), float(d["latency_s"]))
            )
            key = f"{d['provider']}/{d['model']}"
            models[key] = models.get(key, 0) + 1
            n += 1
        inputs.append(
            {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "calls": n}
        )
    if len(rows) < 10:
        sys.stderr.write(f"need at least 10 calls, have {len(rows)}\n")
        return 1
    a = np.array(rows, dtype=float)
    x = np.column_stack([np.ones(len(a)), a[:, 0], a[:, 1]])
    coef, *_ = np.linalg.lstsq(x, a[:, 2], rcond=None)
    coef = np.clip(coef, 0.0, None)
    resid = a[:, 2] - x @ coef
    out = {
        "kind": "linear_tokens",
        "intercept_s": round(float(coef[0]), 6),
        "per_input_token_s": float(f"{coef[1]:.6g}"),
        "per_output_token_s": float(f"{coef[2]:.6g}"),
        "n_calls": len(rows),
        "models": models,
        "inputs": inputs,
        "mean_latency_s": round(float(a[:, 2].mean()), 4),
        "residual_mae_s": round(float(np.abs(resid).mean()), 4),
        "generated_by": "scripts/fit_replay_latency.py",
    }
    args.out.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(
        json.dumps(
            {
                k: out[k]
                for k in (
                    "intercept_s",
                    "per_input_token_s",
                    "per_output_token_s",
                    "n_calls",
                    "residual_mae_s",
                )
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
