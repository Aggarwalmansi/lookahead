"""Measure Claude Code hook recorder overhead (PRD 5.2 budget: < 30 ms per hook).

Runs the exact command `lookahead hooks install` writes (``python -I -S
hook_entry.py <Event>``), as a fresh process, with realistic payloads, and
times each invocation end to end (spawn + interpreter start-up + work + exit).
Also times the ``lookahead-hook`` console script and a bare interpreter
start-up for comparison. Writes data/results/hook_overhead.json.

    uv run python scripts/measure_hook_overhead.py [--n 200]
"""

from __future__ import annotations

import argparse
import json
import platform
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from lookahead.ingest.claude_code_hooks import hook_command

BUDGET_MS = 30.0

BASE = {
    "session_id": "bench-session",
    "transcript_path": "/tmp/x.jsonl",
    "cwd": "/tmp/repo",
    "permission_mode": "default",
}
PAYLOADS = {
    "PreToolUse": {
        **BASE,
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "uv run pytest tests/unit -q", "description": "t"},
        "tool_use_id": "toolu_bench",
    },
    "PostToolUse (50 KB output)": {
        **BASE,
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "uv run pytest tests/unit -q"},
        "tool_use_id": "toolu_bench",
        "tool_response": {"stdout": "." * 50_000, "stderr": ""},
        "duration_ms": 1234,
    },
    "PostToolUse (1 MB output)": {
        **BASE,
        "hook_event_name": "PostToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": "/tmp/repo/big.txt"},
        "tool_use_id": "toolu_bench",
        "tool_response": "y" * 1_000_000,
    },
    "UserPromptSubmit": {
        **BASE,
        "hook_event_name": "UserPromptSubmit",
        "prompt": "please fix the failing test " * 20,
    },
}


def time_cmd(argv: list[str], stdin: bytes, env: dict[str, str], n: int) -> list[float]:
    out = []
    for _ in range(n):
        t = time.perf_counter()
        subprocess.run(argv, input=stdin, env=env, capture_output=True, check=True)
        out.append((time.perf_counter() - t) * 1000.0)
    return out


def summary(ms: list[float]) -> dict[str, float]:
    s = sorted(ms)

    def q(p: float) -> float:
        return s[min(len(s) - 1, int(p * len(s)))]

    return {
        "n": len(s),
        "p50_ms": round(statistics.median(s), 2),
        "p95_ms": round(q(0.95), 2),
        "p99_ms": round(q(0.99), 2),
        "max_ms": round(s[-1], 2),
        "mean_ms": round(statistics.fmean(s), 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--out", type=Path, default=Path("data/results/hook_overhead.json"))
    a = ap.parse_args()
    rows: dict[str, dict[str, float]] = {}
    with tempfile.TemporaryDirectory() as home:
        env = {"LOOKAHEAD_HOME": home, "PATH": "/usr/bin:/bin"}
        warm = shlex.split(hook_command("PreToolUse"))
        time_cmd(warm, json.dumps(PAYLOADS["PreToolUse"]).encode(), env, 5)  # warm FS cache
        rows["baseline: python -I -S -c pass"] = summary(
            time_cmd([sys.executable, "-I", "-S", "-c", "pass"], b"", env, a.n)
        )
        for name, payload in PAYLOADS.items():
            event = name.split(" ")[0]
            rows[f"installed command: {name}"] = summary(
                time_cmd(shlex.split(hook_command(event)), json.dumps(payload).encode(), env, a.n)
            )
        script = shutil.which("lookahead-hook", path=str(Path(sys.executable).parent))
        if script:
            rows["console script lookahead-hook: PreToolUse"] = summary(
                time_cmd(
                    [script, "PreToolUse"], json.dumps(PAYLOADS["PreToolUse"]).encode(), env, a.n
                )
            )
        lines = sum(len(p.read_text().splitlines()) for p in Path(home, "spool").glob("*.jsonl"))
    worst_p95 = max(v["p95_ms"] for k, v in rows.items() if k.startswith("installed"))
    result = {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "processor": platform.processor() or platform.machine(),
        },
        "budget_ms": BUDGET_MS,
        "criterion": "p95 of every installed-command row < budget",
        "spool_lines_written": lines,
        "rows": rows,
        "worst_installed_p95_ms": worst_p95,
        "pass": worst_p95 < BUDGET_MS,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, indent=2) + "\n")
    print("| case | n | p50 ms | p95 ms | p99 ms | max ms |\n|---|---|---|---|---|---|")
    for k, v in rows.items():
        print(f"| {k} | {v['n']} | {v['p50_ms']} | {v['p95_ms']} | {v['p99_ms']} | {v['max_ms']} |")
    print(
        f"\nworst installed p95 = {worst_p95} ms, budget {BUDGET_MS} ms -> "
        f"{'PASS' if result['pass'] else 'FAIL'}; written to {a.out}"
    )
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
