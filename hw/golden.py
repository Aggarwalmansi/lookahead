"""Golden model driver for the M4-HW Verilog predictor (PRD 15.2; ADR 0011).

The arithmetic lives in ``lookahead.predict.hw_perceptron``. This script
handles the files.

    python hw/golden.py trace   # needs data/ (LTF + splits): writes hw/data/
    python hw/golden.py expect  # trace + initial weights -> golden outputs
    python hw/golden.py check   # golden vs RTL outputs and final weights

``trace`` does two things:
- it pretrains the weights on a seeded sample of **train**-split sessions
  (immediate update), giving ``weights_init.hex``;
- it writes the first ``--n`` records of seeded-order **test**-split
  sessions, giving ``trace.hex`` (held out by repository, as all predictor
  evaluation is).

It also measures, on the same test sessions, the accuracy of the shipped
Python M4 (bundle) folded to the 16 groups. That goes into
``trace_meta.json`` for the E10 report.

``expect`` and ``check`` need only the committed ``hw/data`` files, so CI
runs them without the datasets.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HW = ROOT / "hw"
sys.path.insert(0, str(ROOT / "src"))

from lookahead.predict import hw_perceptron as hw  # noqa: E402

DATASETS = ("nebius_swe_agent", "open_swe_traces")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _key(seed: int, sid: str) -> str:
    return hashlib.sha256(f"{seed}:{sid}".encode()).hexdigest()


def _sessions(
    data: Path, split: str
) -> Iterator[tuple[str, list[str], list[bool], list[int], str]]:
    """(session id, tools, failed, M4 event codes, agent) of one split."""
    from lookahead.predict.events import stream_seqs

    split_map = json.loads((data / "splits" / "sessions.json").read_text())["split"]
    for name in DATASETS:
        for s in stream_seqs(data / "ltf" / f"{name}.ltf.jsonl"):
            if split_map.get(s.session_id) != split or not s.events:
                continue
            yield (
                s.session_id,
                [c.tool for c in s.events],
                [c.status != "ok" for c in s.events],
                [c.code for c in s.events],
                s.agent,
            )


def cmd_trace(a: argparse.Namespace) -> int:
    import numpy as np

    from lookahead.predict import perceptron as perc

    t0 = time.monotonic()
    # 1. pretrain on a seeded sample of train sessions, immediate update
    train = sorted(_sessions(a.data, "train"), key=lambda s: _key(a.seed, s[0]))
    w = hw.Weights()
    used = n_train = 0
    for _sid, tools, failed, _codes, _agent in train:
        if n_train >= a.train_records:
            break
        recs = hw.session_records(tools, failed)
        hw.run(recs, w, lag=0)
        n_train += len(recs)
        used += 1
    init = a.out / "weights_init.hex"
    init.write_text(w.to_hex())
    print(f"pretrained on {used} train sessions, {n_train} records ({time.monotonic() - t0:.0f} s)")

    # 2. held-out trace: test sessions in seeded order, cut at exactly n records
    test = sorted(_sessions(a.data, "test"), key=lambda s: _key(a.seed, s[0]))
    records: list[hw.Record] = []
    sessions = []
    for sid, tools, failed, codes, agent in test:
        if len(records) >= a.n:
            break
        recs = hw.session_records(tools, failed)
        take = min(len(recs), a.n - len(records))
        records.extend(recs[:take])
        sessions.append((sid, codes[:take], agent))
    if len(records) < a.n:
        print(f"only {len(records)} test records available", file=sys.stderr)
        return 1
    trace = a.out / "trace.hex"
    trace.write_text("".join(hw.record_hex(r) + "\n" for r in records))

    # 3. accuracy on the same records: M4-HW (pipelined and immediate) and Python M4
    piped = hw.run(records, hw.Weights.from_hex(init.read_text()))
    immediate = hw.run(records, hw.Weights.from_hex(init.read_text()), lag=0)
    bundle = a.bundle
    m4 = perc.Perceptron.from_npz(
        {k: np.load(bundle / f"m4_{k}.npy") for k in ("w", "bias", "meta")}
    )
    agent_codes = json.loads((bundle / "meta.json").read_text())["agent_codes"]
    right_m4 = right_m4_class = n = 0
    for _sid, codes, agent in sessions:
        ac = int(agent_codes.get(agent, 0))
        for t in range(len(codes)):
            idx = perc.inputs(codes[max(0, t - perc.H) : t], ac, m4.bits)
            target = codes[t] >> 1
            pred = int(np.argmax(m4.scores(idx)))
            right_m4 += hw.GROUP_OF[pred] == hw.GROUP_OF[target]
            right_m4_class += pred == target
            m4.train_step(idx, target)  # online, as deployed
            n += 1
    meta = {
        "generated_by": "hw/golden.py trace",
        "seed": a.seed,
        "n_records": len(records),
        "n_test_sessions": len(sessions),
        "train_sessions": used,
        "train_records": n_train,
        "split": "test (repo-level, data/splits/sessions.json)",
        "datasets": list(DATASETS),
        "bundle": bundle.name,
        "files": {"trace.hex": _sha(trace), "weights_init.hex": _sha(init)},
        "accuracy": {
            "m4hw_pipelined": sum(o.pred == r.actual for o, r in zip(piped, records, strict=True))
            / n,
            "m4hw_immediate": sum(
                o.pred == r.actual for o, r in zip(immediate, records, strict=True)
            )
            / n,
            "python_m4_group": right_m4 / n,
            "python_m4_class": right_m4_class / n,
            "majority_group": max(sum(r.actual == g for r in records) for g in range(hw.N_GROUPS))
            / n,
        },
        "state_bytes": {
            "m4hw": hw.N_GROUPS * (hw.N_BITS + 1),
            "python_m4": int(m4.w.size + m4.bias.size),
            "m1_json": (bundle / "m1.json").stat().st_size,
        },
    }
    (a.out / "trace_meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(json.dumps(meta["accuracy"]))
    return 0


def cmd_expect(a: argparse.Namespace) -> int:
    records = [hw.parse_record(x) for x in (a.out / "trace.hex").read_text().split()]
    w = hw.Weights.from_hex((a.out / "weights_init.hex").read_text())
    outs = hw.run(records, w)
    a.build.mkdir(parents=True, exist_ok=True)
    (a.build / "golden.hex").write_text("".join(hw.output_hex(o) + "\n" for o in outs))
    (a.build / "golden_weights.hex").write_text(w.to_hex())
    print(f"golden: {len(outs)} outputs")
    return 0


def cmd_check(a: argparse.Namespace) -> int:
    gold = (a.build / "golden.hex").read_text().split()
    rtl = (a.build / "out.hex").read_text().split()
    gw = (a.build / "golden_weights.hex").read_text().split()
    rw = (a.build / "weights_out.hex").read_text().split()
    n = len(gold)
    mism = [i for i, (g, r) in enumerate(zip(gold, rtl, strict=False)) if g != r]
    wmism = sum(1 for g, r in zip(gw, rw, strict=False) if g != r)
    ok = len(rtl) == n and not mism and len(rw) == len(gw) and wmism == 0
    summary = {
        "records": n,
        "rtl_outputs": len(rtl),
        "mismatches": len(mism) + abs(len(rtl) - n),
        "first_mismatch": mism[0] if mism else None,
        "final_weight_mismatches": wmism,
        "bit_exact": ok,
    }
    (a.build / "check.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("trace", "expect", "check"))
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--bundle", type=Path, default=ROOT / "data" / "models" / "8bb8d21b9143b076")
    ap.add_argument("--out", type=Path, default=HW / "data")
    ap.add_argument("--build", type=Path, default=HW / "build")
    ap.add_argument("--n", type=int, default=100_000)
    ap.add_argument("--train-records", type=int, default=300_000)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    return {"trace": cmd_trace, "expect": cmd_expect, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
