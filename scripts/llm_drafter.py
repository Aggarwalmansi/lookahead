"""LLM-drafter baseline (PRD 8.2 "LLM" row, E2): `make llm-baseline`.

Asks a small local LLM (default ``gemma3:1b`` through Ollama on
**127.0.0.1 only**; no other host is accepted) for the three most likely
next tools at 500 seeded prediction points from **public dataset test
repos** (never the owner's sessions). The prompt holds canonical tool names
and statuses only (``lookahead.predict.drafter``). The same points are
scored for M1, M2 and MIX from the day-7 bundle, replayed causally over the
sampled sessions, so the comparison is paired. 95% CIs by bootstrap over
repos. Name accuracy only: the drafter proposes no arguments.

Writes ``data/results/llm_drafter.json`` and re-renders ``docs/predict``.

    uv run python scripts/llm_drafter.py [--points 500] [--model gemma3:1b]
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from lookahead.predict.drafter import PROMPT_VERSION, parse, prompt
from lookahead.predict.evaluate import ModelRecords, Records, run, summarise
from lookahead.predict.events import CLASSES, Seq, stream_seqs
from lookahead.predict.report import write_all
from lookahead.predict.runtime import M1, M2, M4, MIX, load_bundle

DATASETS = ["nebius_swe_agent", "open_swe_traces"]
HOST = "http://127.0.0.1:11434"


def log(msg: str) -> None:
    print(f"[{datetime.now(UTC):%H:%M:%S}] {msg}", flush=True)


def ollama(path: str, body: dict[str, Any] | None = None, timeout: float = 120) -> Any:
    req = urllib.request.Request(
        HOST + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--docs-dir", type=Path, default=Path("docs/predict"))
    ap.add_argument("--model", default="gemma3:1b")
    ap.add_argument("--points", type=int, default=500)
    ap.add_argument("--sessions", type=int, default=250)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--resamples", type=int, default=1000)
    a = ap.parse_args()
    d = a.data_dir
    res = json.loads((d / "results" / "predict.json").read_text())
    b = load_bundle(d / "models" / res["provenance"]["bundle"])
    try:
        tags = ollama("/api/tags", timeout=5)
        version = ollama("/api/version", timeout=5).get("version")
    except OSError as e:
        sys.exit(f"Ollama is not reachable on {HOST}: {e}")
    digest = next((m["digest"] for m in tags["models"] if m["name"] == a.model), None)
    if digest is None:
        sys.exit(f"model {a.model} is not installed in the local Ollama")

    split_map: dict[str, str] = json.loads((d / "splits" / "sessions.json").read_text())["split"]
    test = [
        s
        for p in DATASETS
        for s in stream_seqs(d / "ltf" / f"{p}.ltf.jsonl")
        if split_map.get(s.session_id) == "test"
    ]
    rng = random.Random(a.seed)
    seqs = sorted(rng.sample(test, min(a.sessions, len(test))), key=lambda s: s.session_id)
    del test
    mx = b.meta["mix"]
    t2 = float(b.meta["m2_temperature"])
    assert b.m4 is not None
    ex = [M1(copy.deepcopy(b.m1)), M2(b.m2, t2), M4(copy.deepcopy(b.m4))]
    mix = MIX(ex, mx["eta"], mx["alpha"], mx["prior"], shared=True)
    log(f"replaying {len(seqs)} test sessions through M1, M2, MIX")
    rec = run(seqs, [ex[0], ex[1], mix], b.args)
    pts = sorted(rng.sample(range(len(rec.repo)), min(a.points, len(rec.repo))))

    llm = ModelRecords(f"LLM {a.model}")
    answered = 0
    lat = []
    for n, j in enumerate(pts):
        seq: Seq = seqs[rec.session[j]]
        i = rec.event[j]
        step = next(evs for k, evs in seq.targets() if k == i)
        truth = {c.tool for c in step}
        t0 = time.perf_counter()
        reply = ollama(
            "/api/generate",
            {"model": a.model, "prompt": prompt(seq.events[:i], seq.agent), "stream": False,
             "format": "json", "options": {"temperature": 0, "seed": a.seed, "num_predict": 64}},
        )  # fmt: skip
        lat.append(time.perf_counter() - t0)
        guess = parse(str(reply.get("response", "")))
        answered += bool(guess)
        llm.name_rank.append(next((r + 1 for r, t in enumerate(guess) if t in truth), 0))
        llm.exact_rank.append(0)
        llm.p_top.append(0.0)
        llm.p_top_raw.append(0.0)
        llm.hit_top.append(0)
        llm.latency_s.append(lat[-1])
        llm.true_class.append(CLASSES.index(step[0].tool))
        if (n + 1) % 50 == 0:
            log(f"  {n + 1}/{len(pts)} points")

    def subset(r: ModelRecords) -> ModelRecords:
        out = ModelRecords(r.name)
        out.name_rank = [r.name_rank[j] for j in pts]
        out.exact_rank = [r.exact_rank[j] for j in pts]
        out.p_top = [r.p_top[j] for j in pts]
        out.p_top_raw = [r.p_top_raw[j] for j in pts]
        out.hit_top = [r.hit_top[j] for j in pts]
        out.latency_s = [r.latency_s[j] for j in pts]
        return out

    sub = Records(
        repo=[rec.repo[j] for j in pts],
        source=[rec.source[j] for j in pts],
        is_end=[rec.is_end[j] for j in pts],
        in_candidates=[rec.in_candidates[j] for j in pts],
        models={llm.name: llm, **{m: subset(r) for m, r in rec.models.items()}},
    )
    summ = summarise(sub, None, a.resamples, a.seed)
    models = {}
    for name, r in summ.items():
        models[name] = {
            "points": r["points"],
            "repos": r["repos"],
            "name_top1": r["name_top1"].to_json(),
            "name_top3": r["name_top3"].to_json(),
            "exact_top1": r["exact_top1"].to_json(),
        }
    models[llm.name]["answered"] = answered
    models[llm.name]["latency_ms_p50"] = float(np.median(lat) * 1000)
    models[llm.name]["latency_ms_p99"] = float(np.percentile(lat, 99) * 1000)
    out = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "bundle": res["provenance"]["bundle"],
        "model": a.model,
        "model_digest": digest,
        "ollama_version": version,
        "prompt_version": PROMPT_VERSION,
        "points": len(pts),
        "sessions": len(seqs),
        "seed": a.seed,
        "note": (
            f"{a.model} via local Ollama {version} (digest {digest[:12]}), "
            f"prompt v{PROMPT_VERSION}, temperature 0, "
            f"on {len(pts)} seeded points from {len(seqs)} public test sessions; the prompt holds "
            "the last 16 canonical tools and statuses only. M1/M2/MIX are scored on the same "
            "points. Name accuracy only (the drafter proposes no arguments); a reply with no "
            "valid tool counts as a miss."
        ),
        "models": models,
    }
    (d / "results" / "llm_drafter.json").write_text(json.dumps(out, indent=1) + "\n")
    tr = d / "results" / "transfer.json"
    write_all(a.docs_dir, res, json.loads(tr.read_text()) if tr.exists() else None, out)
    log(f"done: {json.dumps({k: v['name_top1']['value'] for k, v in models.items()})}")


if __name__ == "__main__":
    main()
