"""Train, calibrate and evaluate the next-tool predictors (PRD 8, days 6-7): `make predict`.

1. Stream the dataset LTF (``data/ltf/{nebius_swe_agent,open_swe_traces}``)
   twice: training sequences, popular calls and the kept evaluation
   sessions (all test repos, a seeded sample of validation repos), then
   sampled M2 rows and ranker groups (train + validation repos from
   ``data/splits``).
2. Fit M0, M1 (Kneser-Ney, order 4), M2 (LightGBM) + argument ranker, M4
   (perceptron) and M3 (GRU). Temperatures for M2/M3/M4, the MIX (Hedge)
   parameters and one isotonic calibrator per model are fitted on the
   validation sample only. Save a bundle to ``data/models``.
3. Replay the **test repos** causally through every model (online models
   learn as deployed) with calibration, and the owner's Claude Code
   sessions (never trained on) as a separate table; bootstrap 95% CIs over
   repos (1,000 resamples). Ablations on a seeded sample of test sessions.
4. Measure per-call ``predict`` latency of each model on its own.

Writes ``data/results/predict.json`` and, through
:mod:`lookahead.predict.report`, ``docs/predict/p1.md`` and the P1/P3
figures (P2 comes from ``scripts/transfer_matrix.py``, the LLM row from
``scripts/llm_drafter.py``; both are folded in when their results exist).

    uv run python scripts/train_predictors.py [--seed 0] [--val-sessions 1500]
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

from lookahead.predict.evaluate import (
    Records,
    non_overlapping,
    reliability_bins,
    run,
    summarise,
)
from lookahead.predict.events import Seq, stream_seqs
from lookahead.predict.features import FEATURE_NAMES
from lookahead.predict.gbdt import NameGBDT
from lookahead.predict.mix import tune
from lookahead.predict.ngram import KneserNey
from lookahead.predict.report import write_all
from lookahead.predict.runtime import (
    M0,
    M1,
    M2,
    M3,
    M4,
    MIX,
    Extras,
    NameModel,
    Predictor,
    save_bundle,
)
from lookahead.predict.train import (
    expert_dists,
    first_pass,
    fit_all,
    fit_calibrators,
    fit_m3,
    fit_m4,
    m2_temperature,
    second_pass,
)

DATASETS = ["nebius_swe_agent", "open_swe_traces"]
MIX_EXPERTS = ["M1", "M2", "M4"]
OUTPUT_FEATURES = ("last_status", "last_test_failed", "last_traceback", "last_mentions")
ECE_TARGET = 0.05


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


def sampled(session_id: str, seed: int, rate: float) -> bool:
    """Deterministic per-session coin (independent of stream order)."""
    h = hashlib.sha256(f"{seed}:{session_id}".encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64 < rate


def latency(
    predictors: dict[str, Predictor], seqs: list[Seq], n_points: int, seed: int
) -> dict[str, dict[str, float]]:
    rng = random.Random(seed)
    sample = rng.sample(seqs, min(len(seqs), 400))
    out = {}
    for name, pred in predictors.items():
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
        out[name] = {
            "n": len(ms),
            "p50_ms": float(np.percentile(ms, 50)),
            "p99_ms": float(np.percentile(ms, 99)),
            "max_ms": float(ms.max()),
        }
    return out


def to_json(summary: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        m: {k: (v.to_json() if hasattr(v, "to_json") else v) for k, v in r.items()}
        for m, r in summary.items()
    }


def reliability(rec: Records) -> dict[str, dict[str, list[list[float]]]]:
    out = {}
    for name, r in rec.models.items():
        y = np.asarray(r.hit_top, dtype=float)
        cy = np.asarray(r.cand_hit, dtype=float)
        out[name] = {
            "raw": [list(b) for b in reliability_bins(np.asarray(r.p_top_raw), y)],
            "calibrated": [list(b) for b in reliability_bins(np.asarray(r.p_top), y)],
            "raw_all": [list(b) for b in reliability_bins(np.asarray(r.cand_p_raw), cy)],
            "calibrated_all": [list(b) for b in reliability_bins(np.asarray(r.cand_p), cy)],
        }
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--docs-dir", type=Path, default=Path("docs/predict"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--m2-rate", type=float, default=0.35)
    ap.add_argument("--rank-rate", type=float, default=0.25)
    ap.add_argument("--val-sessions", type=int, default=1500, help="validation sample size")
    ap.add_argument("--ablation-sessions", type=int, default=1000)
    ap.add_argument("--m4-epochs", type=int, default=3)
    ap.add_argument("--gru-epochs", type=int, default=8)
    ap.add_argument("--resamples", type=int, default=1000)
    ap.add_argument("--latency-points", type=int, default=5000)
    a = ap.parse_args()
    t_start = time.monotonic()
    d = a.data_dir
    paths = [d / "ltf" / f"{n}.ltf.jsonl" for n in DATASETS]
    if not all(p.exists() for p in paths):
        sys.exit("dataset LTF missing; run `make data` first")
    split_map: dict[str, str] = json.loads((d / "splits" / "sessions.json").read_text())["split"]
    n_val = sum(1 for v in split_map.values() if v == "validation")
    val_rate = min(1.0, a.val_sessions / max(n_val, 1))

    def split_of(s: Seq) -> str | None:
        return split_map.get(s.session_id)

    def keep(s: Seq, split: str) -> bool:
        return split == "test" or sampled(s.session_id, a.seed, val_rate)

    timings: dict[str, float] = {}
    t0 = time.monotonic()
    log("pass 1: sequences, popular calls, kept test + validation sessions")
    fp = first_pass(stream_all(paths), split_of, keep={"test", "validation"}, keep_filter=keep)
    test = [s for s in fp.kept if split_map[s.session_id] == "test"]
    val = [s for s in fp.kept if split_map[s.session_id] == "validation"]
    fp.kept = []
    log(f"  sessions by split {dict(fp.sessions_by_split)}; kept test {len(test)}, val {len(val)}")
    log("pass 2: M2 rows and ranker groups")
    codes = fp.agent_codes()
    rows = second_pass(
        stream_all(paths), split_of, fp.popular(), codes, a.seed, a.m2_rate, a.rank_rate
    )
    tr_rows, va_rows = rows["train"], rows["validation"]
    log(f"  M2 rows train {len(tr_rows.y):,} val {len(va_rows.y):,}; ranker groups train "
        f"{len(tr_rows.groups):,} val {len(va_rows.groups):,}")  # fmt: skip
    timings["passes_s"] = time.monotonic() - t0

    t0 = time.monotonic()
    tr = fit_all(fp, rows, a.seed)
    t2 = m2_temperature(tr.m2, va_rows)
    timings["fit_m0_m1_m2_ranker_s"] = time.monotonic() - t0
    log(f"  M2 {tr.m2.best_iteration} rounds (T={t2:.3f}), ranker {tr.ranker.best_iteration}")

    t0 = time.monotonic()
    m4, m4_acc = fit_m4(fp, codes, val, a.seed, epochs=a.m4_epochs)
    timings["fit_m4_s"] = time.monotonic() - t0
    log(f"  M4 train acc by epoch {[round(x, 3) for x in m4_acc]}, T={m4.temperature:.3f}")
    t0 = time.monotonic()
    m3, m3_hist = fit_m3(fp, codes, val, a.seed, log=log, epochs=a.gru_epochs)
    timings["fit_m3_s"] = time.monotonic() - t0
    log(f"  M3 {len(m3_hist)} epochs, T={m3.temperature:.3f}")

    # ablation-only models (fitted before the training data is dropped)
    t0 = time.monotonic()
    m1_k = {k: KneserNey(order=k) for k in (1, 2, 3)}
    for m in m1_k.values():
        m.fit(fp.train_tokens)
    no_out = [i for i, n in enumerate(FEATURE_NAMES) if n not in OUTPUT_FEATURES]
    m2_no = NameGBDT.fit(
        np.asarray(tr_rows.x), np.asarray(tr_rows.y), np.asarray(va_rows.x),
        np.asarray(va_rows.y), seed=a.seed, columns=no_out,
    )  # fmt: skip
    t2_no = m2_temperature(m2_no, va_rows, no_out)
    timings["fit_ablations_s"] = time.monotonic() - t0
    data_rows = {k: len(v.y) for k, v in rows.items()}
    data_groups = {k: len(v.groups) for k, v in rows.items()}
    del rows, tr_rows
    fp.train_tokens, fp.train_codes = [], []

    def experts(online: bool = True) -> list[NameModel]:
        return [M1(copy.deepcopy(tr.m1), online), M2(tr.m2, t2), M4(copy.deepcopy(m4), online)]

    t0 = time.monotonic()
    log(f"MIX: expert distributions on {len(val)} validation sessions")
    dists, y_val, keys = expert_dists(val, experts(), codes)
    tuned = tune(dists, y_val, keys)
    del dists
    mix_meta = {"eta": tuned.eta, "alpha": tuned.alpha, "prior": tuned.prior,
                "experts": MIX_EXPERTS}  # fmt: skip
    log(f"  eta {tuned.eta} alpha {tuned.alpha} prior {[round(p, 3) for p in tuned.prior]}")

    def models() -> list[NameModel]:
        ex = experts()
        mix = MIX(ex, tuned.eta, tuned.alpha, tuned.prior, shared=True)
        return [M0(tr.m0), ex[0], ex[1], M3(m3), ex[2], mix]

    log("validation replay for isotonic calibration")
    val_rec = run(val, models(), tr.args)
    cals = fit_calibrators(val_rec)
    val_summary = summarise(val_rec, None, 200, a.seed)
    del val_rec
    timings["calibration_s"] = time.monotonic() - t0

    data_hash = file_sha([*paths, d / "splits" / "sessions.json"])
    bundle = save_bundle(
        d / "models", tr.m2, tr.ranker, tr.m1, tr.m0, tr.args,
        {"train_data_sha256": data_hash, "seed": a.seed, "m2_rate": a.m2_rate,
         "rank_rate": a.rank_rate, "default_model": "MIX"},
        Extras(t2, m3, m4, mix_meta, cals),
    )  # fmt: skip
    log(f"  bundle {bundle}")

    log(f"evaluating {len(test)} test sessions")
    t0 = time.monotonic()
    rec = run(test, models(), tr.args, calibrators=cals)
    timings["eval_test_s"] = time.monotonic() - t0
    src = np.asarray(rec.source)
    all_test = summarise(rec, None, a.resamples, a.seed)
    results: dict[str, Any] = {"all test repos": to_json(all_test)}
    for s in sorted(set(rec.source)):
        results[f"test repos: {s}"] = to_json(summarise(rec, src == s, a.resamples, a.seed))
    rel = reliability(rec)
    del rec
    cc_path = d / "ltf" / "claude_code.ltf.jsonl"
    if cc_path.exists():
        cc = list(stream_seqs(cc_path))
        cc_rec = run(cc, models(), tr.args, calibrators=cals)
        results["owner's Claude Code (all sessions, never trained on)"] = to_json(
            summarise(cc_rec, None, a.resamples, a.seed)
        )

    log(f"ablations on {a.ablation_sessions} test sessions")
    t0 = time.monotonic()
    ab_seqs = random.Random(a.seed).sample(test, min(a.ablation_sessions, len(test)))
    ex_static = experts(online=False)
    ab_models: list[NameModel] = [
        *models()[1:],
        *[M1(copy.deepcopy(m), True, name=f"M1 k={k}") for k, m in m1_k.items()],
        ex_static[0],
        ex_static[2],
        MIX(ex_static, tuned.eta, tuned.alpha, tuned.prior, shared=True, adapt=False),
        M2(m2_no, t2_no, no_out, name="M2 -output features"),
    ]
    ab_rec = run(ab_seqs, ab_models, tr.args)  # uncalibrated: accuracy only
    ablations = {
        "sessions": len(ab_seqs),
        "results": to_json(summarise(ab_rec, None, a.resamples, a.seed)),
    }
    del ab_rec
    timings["ablations_s"] = time.monotonic() - t0

    log("latency")
    solo = experts()
    preds = {
        "M0": Predictor(M0(tr.m0), tr.args, calibrator=cals["M0"]),
        "M1": Predictor(solo[0], tr.args, calibrator=cals["M1"]),
        "M2": Predictor(M2(tr.m2, t2), tr.args, calibrator=cals["M2"]),
        "M3": Predictor(M3(m3), tr.args, calibrator=cals["M3"]),
        "M4": Predictor(solo[2], tr.args, calibrator=cals["M4"]),
        "MIX": Predictor(
            MIX(experts(), tuned.eta, tuned.alpha, tuned.prior), tr.args, calibrator=cals["MIX"]
        ),
    }
    lat = latency(preds, test, a.latency_points, a.seed)

    mix_res = all_test["MIX"]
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
            "timings_s": {k: round(v, 1) for k, v in timings.items()},
            "total_s": round(time.monotonic() - t_start, 1),
        },
        "data": {
            "sessions_by_split": dict(fp.sessions_by_split),
            "test_sessions": len(test),
            "validation_sessions_used": len(val),
            "m2_rows": data_rows,
            "ranker_groups": data_groups,
            "ranker_recall": tr.args.recall,
            "m2_rounds": tr.m2.best_iteration,
            "ranker_rounds": tr.ranker.best_iteration,
            "m4_train_accuracy_by_epoch": m4_acc,
            "m3_history": m3_hist,
        },
        "calibration": {
            "m2_temperature": t2,
            "m3_temperature": m3.temperature,
            "m4_temperature": m4.temperature,
            "mix": {**mix_meta, "val_nll": tuned.val_nll, "grid": tuned.grid},
            "validation_ece_raw": {m: v["ece_raw"].value for m, v in val_summary.items()},
            "calibrator_maps": {m: sorted(c.maps) for m, c in cals.items()},
        },
        "results": results,
        "reliability": rel,
        "ablations": ablations,
        "latency": lat,
        "acceptance": {
            "m2_beats_m1_exact_top1_non_overlapping_ci": non_overlapping(
                all_test["M2"]["exact_top1"], all_test["M1"]["exact_top1"]
            ),
            "m3_beats_m2_name_top1_non_overlapping_ci": non_overlapping(
                all_test["M3"]["name_top1"], all_test["M2"]["name_top1"]
            ),
            "shipped_model": "MIX",
            "ece_target": ECE_TARGET,
            "ece_top_below_target": mix_res["ece"].value < ECE_TARGET,
            "ece_all_below_target": mix_res["ece_all"].value < ECE_TARGET,
            "ece_below_target_by_model": {
                m: {"top": v["ece"].value < ECE_TARGET, "all": v["ece_all"].value < ECE_TARGET}
                for m, v in all_test.items()
            },
            "p99_latency_under_2ms": {m: v["p99_ms"] < 2.0 for m, v in lat.items()},
        },
    }
    res_dir = d / "results"
    res_dir.mkdir(parents=True, exist_ok=True)
    (res_dir / "predict.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    render(res_dir, a.docs_dir)
    log(f"done in {out['provenance']['total_s']} s -> {res_dir / 'predict.json'}, {a.docs_dir}")


def render(res_dir: Path, docs_dir: Path) -> None:
    def load(name: str) -> Any:
        p = res_dir / name
        return json.loads(p.read_text()) if p.exists() else None

    for p in write_all(
        docs_dir, load("predict.json"), load("transfer.json"), load("llm_drafter.json")
    ):
        log(f"  wrote {p}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--render-only"]:
        render(Path("data/results"), Path("docs/predict"))
    else:
        main()
