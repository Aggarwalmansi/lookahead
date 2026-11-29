"""Train and evaluate the next-tool predictors (PRD 8, day 6): `make predict`.

1. Stream the dataset LTF (``data/ltf/{nebius_swe_agent,open_swe_traces}``)
   twice: collect training sequences and popular calls, then sampled M2 rows
   and ranker groups (train + validation repos from ``data/splits``).
2. Fit M0, M1 (interpolated Kneser-Ney, order 4), M2 (LightGBM) and the
   argument ranker (LightGBM lambdarank); save a bundle to ``data/models``.
3. Replay the **test repos** causally through M0, M1 (online) and M2, and the
   owner's Claude Code sessions (never trained on) as a separate column;
   bootstrap 95% CIs over repos (1,000 resamples).
4. Measure per-call ``predict`` latency of each model on its own (no shared
   caches) over a sample of test points.

Writes ``data/results/predict_day6.json`` and ``docs/predict/p1.md``.

    uv run python scripts/train_predictors.py [--seed 0] [--m2-rate 0.35] [--rank-rate 0.25]
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import platform
import random
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from lookahead.predict.evaluate import Records, non_overlapping, run, summarise
from lookahead.predict.events import Seq, stream_seqs
from lookahead.predict.runtime import M0, M1, M2, NameModel, Predictor, save_bundle
from lookahead.predict.train import first_pass, fit_all, second_pass

DATASETS = ["nebius_swe_agent", "open_swe_traces"]
METRICS = [
    "name_top1",
    "name_top3",
    "name_mrr",
    "exact_top1",
    "exact_top3",
    "exact_mrr",
    "args_ceiling",
    "brier",
    "ece",
]


def log(msg: str) -> None:
    print(f"[{datetime.now(UTC):%H:%M:%S}] {msg}", flush=True)


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def file_sha(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        with p.open("rb") as fh:
            while chunk := fh.read(1 << 20):
                h.update(chunk)
    return h.hexdigest()


def stream_all(paths: list[Path]) -> Any:
    for p in paths:
        yield from stream_seqs(p)


def latency(
    models: list[NameModel], args: Any, seqs: list[Seq], n_points: int, seed: int
) -> dict[str, dict[str, float]]:
    rng = random.Random(seed)
    sample = rng.sample(seqs, min(len(seqs), 400))
    out = {}
    for m in models:
        pred = Predictor(copy.deepcopy(m) if m.name.startswith("M1") else m, args)
        times: list[float] = []
        for s in sample:
            st = pred.start(s.agent)
            for _i, evs in s.targets():
                t0 = time.perf_counter()
                pred.predict(st, s.agent)
                times.append(time.perf_counter() - t0)
                for c in evs:
                    pred.update(st, c)
                if len(times) >= n_points:
                    break
            if len(times) >= n_points:
                break
        ms = np.asarray(times) * 1000
        out[m.name] = {
            "n": len(ms),
            "p50_ms": float(np.percentile(ms, 50)),
            "p99_ms": float(np.percentile(ms, 99)),
            "max_ms": float(ms.max()),
        }
    return out


def table(rows: dict[str, dict[str, Any]], title: str) -> list[str]:
    L = [f"### {title}", "", "| model | points | repos | " + " | ".join(METRICS) + " |",
         "|---" * (len(METRICS) + 3) + "|"]  # fmt: skip
    for name, r in rows.items():
        cells = [
            f"{r[k]['value']:.3f} [{r[k]['ci95_lo']:.3f}, {r[k]['ci95_hi']:.3f}]" for k in METRICS
        ]
        L.append(f"| {name} | {r['points']:,} | {r['repos']:,} | " + " | ".join(cells) + " |")
    return [*L, ""]


def to_json(summary: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        m: {k: (v.to_json() if hasattr(v, "to_json") else v) for k, v in r.items()}
        for m, r in summary.items()
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--m2-rate", type=float, default=0.35)
    ap.add_argument("--rank-rate", type=float, default=0.25)
    ap.add_argument("--resamples", type=int, default=1000)
    ap.add_argument("--latency-points", type=int, default=5000)
    ap.add_argument("--out-md", type=Path, default=Path("docs/predict/p1.md"))
    a = ap.parse_args()
    t_start = time.monotonic()
    d = a.data_dir
    paths = [d / "ltf" / f"{n}.ltf.jsonl" for n in DATASETS]
    if not all(p.exists() for p in paths):
        sys.exit("dataset LTF missing; run `make data` first")
    split_map: dict[str, str] = json.loads((d / "splits" / "sessions.json").read_text())["split"]

    def split_of(s: Seq) -> str | None:
        return split_map.get(s.session_id)

    log("pass 1: sequences, popular calls, test sessions")
    fp = first_pass(stream_all(paths), split_of, keep={"test"})
    log(f"  sessions by split {dict(fp.sessions_by_split)}; test kept {len(fp.kept)}")
    log("pass 2: M2 rows and ranker groups")
    rows = second_pass(
        stream_all(paths), split_of, fp.popular(), fp.agent_codes(), a.seed, a.m2_rate, a.rank_rate
    )
    tr_rows, va_rows = rows["train"], rows["validation"]
    log(f"  M2 rows train {len(tr_rows.y):,} val {len(va_rows.y):,}; ranker groups train "
        f"{len(tr_rows.groups):,} val {len(va_rows.groups):,}")  # fmt: skip
    t0 = time.monotonic()
    tr = fit_all(fp, rows, a.seed)
    fit_s = time.monotonic() - t0
    rounds = f"M2 {tr.m2.best_iteration} rounds, ranker {tr.ranker.best_iteration}"
    log(f"  fitted in {fit_s:.1f} s ({rounds})")
    data_hash = file_sha([*paths, d / "splits" / "sessions.json"])
    bundle = save_bundle(
        d / "models", tr.m2, tr.ranker, tr.m1, tr.m0, tr.args,
        {"train_data_sha256": data_hash, "seed": a.seed, "m2_rate": a.m2_rate,
         "rank_rate": a.rank_rate, "created_at": datetime.now(UTC).isoformat(timespec="seconds")},
    )  # fmt: skip
    log(f"  bundle {bundle}")

    def models() -> list[NameModel]:
        return [M0(tr.m0), M1(copy.deepcopy(tr.m1)), M2(tr.m2)]

    log(f"evaluating {len(fp.kept)} test sessions")
    t0 = time.monotonic()
    rec: Records = run(fp.kept, models(), tr.args)
    eval_s = time.monotonic() - t0
    src = np.asarray(rec.source)
    results: dict[str, Any] = {
        "all test repos": to_json(summarise(rec, None, a.resamples, a.seed)),
    }
    for s in sorted(set(rec.source)):
        results[f"test repos: {s}"] = to_json(summarise(rec, src == s, a.resamples, a.seed))
    cc_path = d / "ltf" / "claude_code.ltf.jsonl"
    if cc_path.exists():
        cc = [s for s in stream_seqs(cc_path)]
        cc_rec = run(cc, models(), tr.args)
        results["owner's Claude Code (all sessions, never trained on)"] = to_json(
            summarise(cc_rec, None, a.resamples, a.seed)
        )
    log("latency")
    lat = latency(models(), tr.args, fp.kept, a.latency_points, a.seed)
    all_test = summarise(rec, None, a.resamples, a.seed)
    m2_beats_m1 = non_overlapping(all_test["M2"]["exact_top1"], all_test["M1"]["exact_top1"])
    out = {
        "provenance": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git_commit": git_commit(),
            "train_data_sha256": data_hash,
            "bundle": bundle.name,
            "seed": a.seed,
            "resamples": a.resamples,
            "machine": f"{platform.system()} {platform.release()} {platform.machine()}",
            "python": platform.python_version(),
            "fit_s": round(fit_s, 1),
            "eval_s": round(eval_s, 1),
            "total_s": round(time.monotonic() - t_start, 1),
        },
        "data": {
            "sessions_by_split": dict(fp.sessions_by_split),
            "m2_rows": {k: len(v.y) for k, v in rows.items()},
            "ranker_groups": {k: len(v.groups) for k, v in rows.items()},
            "ranker_recall": tr.args.recall,
            "m2_rounds": tr.m2.best_iteration,
            "ranker_rounds": tr.ranker.best_iteration,
        },
        "results": results,
        "latency": lat,
        "acceptance": {
            "m2_beats_m1_exact_top1_non_overlapping_ci": m2_beats_m1,
            "p99_latency_under_2ms": {m: v["p99_ms"] < 2.0 for m, v in lat.items()},
        },
    }
    res_path = d / "results" / "predict_day6.json"
    res_path.parent.mkdir(parents=True, exist_ok=True)
    res_path.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    L = ["# P1: next-tool prediction (day 6)", "",
         "Generated by `make predict` (`scripts/train_predictors.py`); do not edit by hand. "
         f"Commit `{out['provenance']['git_commit']}`, bundle `{bundle.name}`, seed {a.seed}. "
         "Values are point estimates with 95% CIs from a bootstrap over repos "
         f"({a.resamples} resamples). Exact = the predicted call's arguments match "
         "(same signature as `args_key`). Probabilities are not calibrated yet (day 7); "
         "ECE and Brier are of the top candidate.", ""]  # fmt: skip
    for title, r in results.items():
        L += table(r, title)
    L += [
        "### Latency of `predict` (one step, all candidates)",
        "",
        "| model | n | p50 ms | p99 ms | max ms |",
        "|---|---|---|---|---|",
    ]
    for m, v in lat.items():
        L.append(
            f"| {m} | {v['n']:,} | {v['p50_ms']:.3f} | {v['p99_ms']:.3f} | {v['max_ms']:.3f} |"
        )
    L += [
        "",
        "M2 beats M1 on exact-call top-1 with non-overlapping CIs (all test repos): "
        f"**{m2_beats_m1}**.",
        "",
    ]
    a.out_md.parent.mkdir(parents=True, exist_ok=True)
    a.out_md.write_text("\n".join(L))
    log(f"done in {out['provenance']['total_s']} s -> {res_path}, {a.out_md}")


if __name__ == "__main__":
    main()
