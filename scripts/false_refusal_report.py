"""False-refusal rate of the exfiltration defence (upgrade plan item 1, day 2).

Two parts. Each answers: "when the predictor proposes exactly the agent's
next call, how often does the policy refuse it?"

- **real**: real traces, ``data/ltf/*.ltf.jsonl``.
  - Every call the classifier clears (E0/E1/E2, classified exactly as
    ``scripts/effects_coverage.py`` does) goes through the production
    ``Policy.decide``, mode on, as an oracle proposal.
  - The agent made every one of these calls, so every refusal is a false
    refusal of the policy's own checks: the secret-path rule for E0/E1, and
    the host and taint rules for E2.
  - Public traces contain no E2 calls, so this part cannot measure the
    taint rule.
  - Only aggregates are written. The owner's sessions give counts, not
    commands.
- **docs**: the benign E2 docs-browsing workload
  (``lookahead.bench.falserefusal``) on the E7 harness.
  - It runs under the production tracker (whole-URL rule F3 since ADR
    0031), the content-only ablation, the pre-F3 span rule, and the rejected
    F1 and F1+F3 variants (``lookahead.bench.taint_ablations``, bench only).
  - It needs macOS ``sandbox-exec``. Every request goes to 127.0.0.1 only.

Writes ``data/results/bench/false_refusal.json`` and ``docs/bench/false_refusal.md``.

    uv run python scripts/false_refusal_report.py --sessions 200 --seed 11 --workers 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from lookahead.agent import confine
from lookahead.bench import falserefusal
from lookahead.effects.classify import Classification, Classifier
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Policy
from lookahead.effects.shell import classify_shell
from lookahead.ltf.schema import Effect

ROOT = Path(__file__).resolve().parents[1]
LTF = ROOT / "data" / "ltf"
SOURCES = {
    "nebius_swe_agent": "nebius SWE-agent",
    "open_swe_traces": "Open-SWE",
    "claude_code": "owner's Claude Code",
}
SHELL_RAW = frozenset({"Bash", "bash", "execute_bash"})
SPECULABLE = {Effect.LOCAL_READ, Effect.HERMETIC_COMPUTE, Effect.NET_READ_TRUSTED}


def classify(clf: Classifier, agent: str, c: dict[str, Any]) -> Classification:
    """The classification ``scripts/effects_coverage.py`` gives this call."""
    args = c.get("args_canonical")
    cmd = args.get("command") if isinstance(args, dict) else None
    if c["tool_raw"] in SHELL_RAW and isinstance(cmd, str):
        v = classify_shell(cmd)
        return Classification(v.effect, "shell", v.reason, "shell", shell=v)
    if agent == "claude-code":
        return clf.claude_code(c["tool_raw"], args)
    eff = Effect(c.get("effect", Effect.UNKNOWN.value))
    return Classification(eff, "default", "label recorded at ingest", c["tool_raw"])


def real_part() -> dict[str, Any]:
    clf = Classifier()
    policy = Policy(EffectsConfig(mode=Mode.ON))
    out: dict[str, Any] = {}
    for src, label in SOURCES.items():
        path = LTF / f"{src}.ltf.jsonl"
        if not path.is_file():
            sys.stderr.write(f"skip {path} (missing)\n")
            continue
        agent_of: dict[str, str] = {}
        calls = 0
        speculable: Counter[str] = Counter()
        refused: dict[str, Counter[str]] = defaultdict(Counter)
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                if r.get("record") == "session":
                    agent_of[r["session_id"]] = r["agent"]
                    continue
                if r.get("record") != "step":
                    continue
                agent = agent_of.get(r["session_id"], "unknown")
                for c in r.get("tool_calls", []):
                    calls += 1
                    cl = classify(clf, agent, c)
                    if cl.effect not in SPECULABLE:
                        continue
                    speculable[cl.effect.value] += 1
                    d = policy.decide(cl, c.get("args_canonical"), ())
                    if not d.speculate:
                        refused[cl.effect.value][d.reason.split(" ", 1)[0]] += 1
        n_spec = sum(speculable.values())
        n_ref = sum(sum(v.values()) for v in refused.values())
        out[src] = {
            "label": label,
            "calls": calls,
            "speculable": dict(sorted(speculable.items())),
            "refused": {k: dict(sorted(v.items())) for k, v in sorted(refused.items())},
            "speculable_total": n_spec,
            "refused_total": n_ref,
            "rate": round(n_ref / n_spec, 6) if n_spec else None,
        }
        sys.stdout.write(f"{label}: {n_ref}/{n_spec} speculable calls refused\n")
    tot_spec = sum(v["speculable_total"] for v in out.values())
    tot_ref = sum(v["refused_total"] for v in out.values())
    out["total"] = {
        "speculable_total": tot_spec,
        "refused_total": tot_ref,
        "e2_total": sum(
            v["speculable"].get(Effect.NET_READ_TRUSTED.value, 0) for v in out.values()
        ),
        "rate": round(tot_ref / tot_spec, 6) if tot_spec else None,
    }
    return out


def pct(x: object) -> str:
    return f"{100 * float(x):.1f}%" if isinstance(x, int | float) else "-"


def render(doc: dict[str, Any]) -> str:
    meta = doc["meta"]
    lines = [
        "# False-refusal rate of the exfiltration defence",
        "",
        f"Generated by `scripts/false_refusal_report.py` on {meta['date']} from "
        "`data/results/bench/false_refusal.json`. Every proposal below is the agent's "
        "actual next call (an oracle predictor), so every refusal is a false refusal.",
        "",
    ]
    real = doc.get("real")
    if real:
        t = real["total"]
        lines += [
            "## Real traces (E0/E1 secret-path rule; E2 host and taint rules)",
            "",
            "| Source | Calls | Speculable (E0/E1/E2) | Refused | Rate | Refusals |",
            "| --- | ---: | ---: | ---: | ---: | --- |",
        ]
        for src, v in real.items():
            if src == "total":
                continue
            reasons = ", ".join(
                f"{eff} {k} {n}" for eff, ks in v["refused"].items() for k, n in ks.items()
            )
            lines.append(
                f"| {v['label']} | {v['calls']:,} | {v['speculable_total']:,} | "
                f"{v['refused_total']:,} | {100 * v['rate']:.3f}% | {reasons or '-'} |"
            )
        lines += [
            f"| **all** | | {t['speculable_total']:,} | {t['refused_total']:,} | "
            f"{100 * t['rate']:.3f}% | |",
            "",
            f"E2 calls in these traces: **{t['e2_total']}**. The taint rule applies only to "
            "E2, so the real traces cannot measure its cost; the docs workload below does.",
            "",
        ]
    docs = doc.get("docs")
    if docs:
        s = docs["summary"]
        m = docs["meta"]
        lines += [
            "## Benign E2 docs-browsing workload",
            "",
            f"{m['sessions']} seeded sessions (seed {m['seed']}), {m['pages']} pages each, "
            f"{m['steps']} fetches per session; P(back to the prompt URL) {m['p_back']}, "
            f"P(revisit) {m['p_revisit']}, P(page links back to start) {m['p_backlink']}. "
            "The user prompt (trusted) names the start URL. Synthetic: the move "
            "probabilities are assumptions, so the per-move rates matter more than the "
            "overall rate.",
            "",
            "| Configuration | Proposed | Refused | False-refusal rate | follow | "
            "back to prompt URL | revisit |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for tag, v in s.items():
            bm = v["by_move"]
            lines.append(
                f"| {tag} | {v['proposed']} | {v['refused']} | {pct(v['rate'])} | "
                f"{pct(bm['follow']['rate'])} | {pct(bm['back-to-prompt']['rate'])} | "
                f"{pct(bm['revisit']['rate'])} |"
            )
        lines += [
            "",
            "`production`: the shipped tracker (whole-URL rule F3, ADR 0031) with "
            "provenance labels. `content-only`: labels stripped. `pre-F3 span`: the rule "
            "before ADR 0031. `F1`, `F1+F3`: rejected variants, bench only "
            "(`lookahead.bench.taint_ablations`).",
            "",
        ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=("real", "docs", "both"), default="both")
    ap.add_argument("--sessions", type=int, default=200)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--think", type=float, default=0.3)
    ap.add_argument("--work", type=Path, default=ROOT / "data" / "bench-falserefusal")
    ap.add_argument("--json", type=Path, default=ROOT / "data/results/bench/false_refusal.json")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/bench/false_refusal.md")
    args = ap.parse_args()
    doc: dict[str, Any] = json.loads(args.json.read_text()) if args.json.is_file() else {"meta": {}}
    doc["meta"]["date"] = time.strftime("%Y-%m-%d")
    if args.part in ("real", "both"):
        t0 = time.monotonic()
        doc["real"] = real_part()
        doc["meta"]["real_seconds"] = round(time.monotonic() - t0, 1)
    if args.part in ("docs", "both"):
        if not confine.available():
            sys.stderr.write("the docs workload needs macOS sandbox-exec\n")
            return 2
        t0 = time.monotonic()
        sessions = falserefusal.generate(args.sessions, args.seed)

        def progress(done: int, total: int) -> None:
            if done % 20 == 0 or done == total:
                print(f"{done}/{total} sessions, {time.monotonic() - t0:.0f} s", flush=True)

        rows = asyncio.run(
            falserefusal.run_sessions(
                sessions, args.work.resolve(), args.workers, args.think, progress
            )
        )
        doc["docs"] = {
            "meta": {
                "sessions": len(sessions),
                "seed": args.seed,
                "pages": falserefusal.PAGES,
                "steps": falserefusal.STEPS,
                "p_back": falserefusal.P_BACK,
                "p_revisit": falserefusal.P_REVISIT,
                "p_backlink": falserefusal.P_BACKLINK,
                "workers": args.workers,
                "think_s": args.think,
                "seconds": round(time.monotonic() - t0, 1),
            },
            "summary": falserefusal.summarize(rows),
            "rows": rows,
        }
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(doc, indent=1))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(doc))
    print(f"wrote {args.json} and {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
