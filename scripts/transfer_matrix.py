"""Transfer matrix (PRD 8.5 RQ2, figure P2): `make predict` (after train_predictors).

Rows: M2 + argument ranker + popular calls trained on the **train repos of
one source** (early stopping on that source's validation repos): nebius
SWE-agent, Open-SWE SWE-agent, Open-SWE OpenHands; plus the pooled day-7
bundle (all sources) for reference. Columns: **test repos** of every source
(at most ``--max-sessions`` sessions each, seeded sample) and the owner's
Claude Code sessions. Metrics: name and exact-call top-1 with 95% CIs from
a bootstrap over repos. Probabilities are not used, so no calibration.

Writes ``data/results/transfer.json`` and re-renders ``docs/predict``.

    uv run python scripts/transfer_matrix.py [--max-sessions 400] [--seed 0]
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lookahead.predict.evaluate import run, summarise
from lookahead.predict.events import Seq, stream_seqs
from lookahead.predict.report import write_all
from lookahead.predict.runtime import M2, ArgsModel, load_bundle
from lookahead.predict.train import first_pass, fit_all, second_pass

DATASETS = ["nebius_swe_agent", "open_swe_traces"]
Group = Callable[[Seq], bool]


def oswe(agent: str) -> Group:
    return lambda s: s.source == "open_swe_traces" and s.agent == agent


TRAIN: dict[str, Group] = {
    "nebius SWE-agent": lambda s: s.source == "nebius_swe_agent",
    "Open-SWE SWE-agent": oswe("swe-agent"),
    "Open-SWE OpenHands": oswe("openhands"),
}
TEST: dict[str, Group] = {
    **TRAIN,
    "Open-SWE Claude Code": oswe("claude-code"),
    "Open-SWE mini-swe-agent": oswe("mini-swe-agent"),
    "Open-SWE OpenCode": oswe("opencode"),
}
OWNER = "owner's Claude Code"


def log(msg: str) -> None:
    print(f"[{datetime.now(UTC):%H:%M:%S}] {msg}", flush=True)


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def stream_all(paths: list[Path]) -> Any:
    for p in paths:
        yield from stream_seqs(p)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--docs-dir", type=Path, default=Path("docs/predict"))
    ap.add_argument("--max-sessions", type=int, default=400)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--m2-rate", type=float, default=0.35)
    ap.add_argument("--rank-rate", type=float, default=0.25)
    ap.add_argument("--resamples", type=int, default=1000)
    a = ap.parse_args()
    t_start = time.monotonic()
    d = a.data_dir
    paths = [d / "ltf" / f"{n}.ltf.jsonl" for n in DATASETS]
    res_path = d / "results" / "predict.json"
    if not all(p.exists() for p in paths) or not res_path.exists():
        sys.exit("run `make data` and scripts/train_predictors.py first")
    split_map: dict[str, str] = json.loads((d / "splits" / "sessions.json").read_text())["split"]

    log("collecting test sessions per column")
    cols: dict[str, list[Seq]] = {c: [] for c in TEST}
    for s in stream_all(paths):
        if split_map.get(s.session_id) != "test":
            continue
        for c, g in TEST.items():
            if g(s):
                cols[c].append(s)
    rng = random.Random(a.seed)
    for c in cols:
        cols[c] = sorted(cols[c], key=lambda s: s.session_id)
        if len(cols[c]) > a.max_sessions:
            cols[c] = rng.sample(cols[c], a.max_sessions)
    cc_path = d / "ltf" / "claude_code.ltf.jsonl"
    if cc_path.exists():
        cols[OWNER] = list(stream_seqs(cc_path))
    log("  " + ", ".join(f"{c}: {len(v)}" for c, v in cols.items()))

    rows: dict[str, tuple[Any, ArgsModel]] = {}
    sizes: dict[str, dict[str, int]] = {}
    for name, g in TRAIN.items():
        log(f"training on {name}")

        def split_of(s: Seq, g: Group = g) -> str | None:
            return split_map.get(s.session_id) if g(s) else None

        fp = first_pass(stream_all(paths), split_of, keep=set())
        data = second_pass(
            stream_all(paths), split_of, fp.popular(), fp.agent_codes(), a.seed, a.m2_rate,
            a.rank_rate,
        )  # fmt: skip
        tr = fit_all(fp, data, a.seed)
        rows[name] = (tr.m2, tr.args)
        sizes[name] = {
            "train_sessions": fp.sessions_by_split.get("train", 0),
            "m2_rows": len(data["train"].y),
            "m2_rounds": tr.m2.best_iteration,
        }
        log(f"  {sizes[name]}")
    pooled = json.loads(res_path.read_text())["provenance"]["bundle"]
    b = load_bundle(d / "models" / pooled)
    rows[f"pooled bundle {pooled}"] = (b.m2, b.args)

    name_m: list[list[Any]] = []
    exact_m: list[list[Any]] = []
    for rname, (m2, args) in rows.items():
        log(f"evaluating {rname}")
        nr, er = [], []
        for seqs in cols.values():
            if not seqs:
                nr.append(None)
                er.append(None)
                continue
            out = summarise(run(seqs, [M2(m2)], args), None, a.resamples, a.seed)["M2"]
            nr.append(out["name_top1"].to_json())
            er.append(out["exact_top1"].to_json())
        name_m.append(nr)
        exact_m.append(er)
    result = {
        "provenance": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git_commit": git_commit(),
            "seed": a.seed,
            "max_sessions": a.max_sessions,
            "resamples": a.resamples,
            "total_s": round(time.monotonic() - t_start, 1),
        },
        "rows": list(rows),
        "cols": list(cols),
        "test_sessions": {c: len(v) for c, v in cols.items()},
        "train": sizes,
        "name_top1": name_m,
        "exact_top1": exact_m,
    }
    (d / "results" / "transfer.json").write_text(json.dumps(result, indent=1) + "\n")

    def load(n: str) -> Any:
        p = d / "results" / n
        return json.loads(p.read_text()) if p.exists() else None

    for p in write_all(a.docs_dir, load("predict.json"), result, load("llm_drafter.json")):
        log(f"  wrote {p}")
    log(f"done in {result['provenance']['total_s']} s")


if __name__ == "__main__":
    main()
