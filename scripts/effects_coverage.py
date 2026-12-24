"""Effect-class coverage of real traces (PRD 7, day 8): `make effects`.

For every tool call in ``data/ltf/*.ltf.jsonl``:

* shell calls (``Bash``, ``bash``, ``execute_bash`` with a ``command``
  string) are classified by ``lookahead.effects.shell``;
* Claude Code calls (``agent == claude-code``) go through the classifier
  with the static registry;
* calls of other scaffolds keep the conservative label recorded at ingest
  (``ltf.vocab``), which is what an unregistered agent gets.

It also times ``classify_shell`` on every shell command (``time.perf_counter_ns``
around each call, after one warm-up pass on a sample).

Writes ``data/results/effects.json`` and ``docs/effects/coverage.md``. Only
aggregates are written; the owner's sessions get class shares, not command
reasons.

    uv run python scripts/effects_coverage.py
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lookahead.effects.classify import Classifier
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
CLASSES = [e.value for e in Effect]
SPECULABLE = {Effect.LOCAL_READ.value, Effect.HERMETIC_COMPUTE.value, Effect.NET_READ_TRUSTED.value}
_QUOTED = re.compile(r"'[^']*'")
# What-if relaxations (NOT what the classifier does; reported to inform a decision):
_DEVNULL = re.compile(r"(?<!\S)(?:\d?>&\d|\d?>\s*/dev/null|&>\s*/dev/null)(?!\S)")
_CD = re.compile(r"^cd\s+[^\s;&|]+\s*&&\s*")
WHAT_IF = {
    "fd_dup_and_devnull": lambda c: _DEVNULL.sub("", c),
    "leading_cd": lambda c: _CD.sub("", c),
    "both": lambda c: _CD.sub("", _DEVNULL.sub("", c)),
}


def git_commit() -> str:
    r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True)
    return r.stdout.decode().strip() or "unknown"


def reason_key(reason: str) -> str:
    """Group reasons: keep the command name for allowlist misses, drop other specifics."""
    if reason.endswith("is not on the read-only allowlist"):
        return reason
    return _QUOTED.sub("'…'", reason)


def pct(n: int, d: int) -> float:
    return round(100.0 * n / d, 2) if d else 0.0


def main() -> int:
    clf = Classifier()
    out: dict[str, Any] = {}
    lat: list[int] = []
    for src, label in SOURCES.items():
        path = LTF / f"{src}.ltf.jsonl"
        if not path.is_file():
            print(f"skip {path} (missing)")
            continue
        t0 = time.time()
        agent_of: dict[str, str] = {}
        by_agent: dict[str, Counter[str]] = defaultdict(Counter)
        shell_by_agent: dict[str, Counter[str]] = defaultdict(Counter)
        reasons: Counter[str] = Counter()
        what_if: Counter[str] = Counter()
        sessions = 0
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                if r.get("record") == "session":
                    agent_of[r["session_id"]] = r["agent"]
                    sessions += 1
                    continue
                if r.get("record") != "step":
                    continue
                agent = agent_of.get(r["session_id"], "unknown")
                for c in r.get("tool_calls", []):
                    args = c.get("args_canonical")
                    cmd = args.get("command") if isinstance(args, dict) else None
                    if c["tool_raw"] in SHELL_RAW and isinstance(cmd, str):
                        t = time.perf_counter_ns()
                        v = classify_shell(cmd)
                        lat.append(time.perf_counter_ns() - t)
                        eff = v.effect.value
                        shell_by_agent[agent][eff] += 1
                        if v.effect is Effect.UNKNOWN:
                            reasons[reason_key(v.reason)] += 1
                            for name, fn in WHAT_IF.items():
                                alt = fn(cmd)
                                if alt != cmd and classify_shell(alt).effect is Effect.LOCAL_READ:
                                    what_if[name] += 1
                    elif agent == "claude-code":
                        eff = clf.claude_code(c["tool_raw"], args).effect.value
                    else:
                        eff = c.get("effect", Effect.UNKNOWN.value)
                    by_agent[agent][eff] += 1
        total = sum(sum(v.values()) for v in by_agent.values())
        shell_total = sum(sum(v.values()) for v in shell_by_agent.values())
        entry: dict[str, Any] = {
            "label": label,
            "sessions": sessions,
            "tool_calls": total,
            "shell_calls": shell_total,
            "by_agent": {
                a: {
                    "calls": sum(cnt.values()),
                    "classes": {k: cnt.get(k, 0) for k in CLASSES},
                    "speculable_pct": pct(
                        sum(cnt.get(k, 0) for k in SPECULABLE), sum(cnt.values())
                    ),
                    "shell_calls": sum(shell_by_agent[a].values()),
                    "shell_classes": {k: shell_by_agent[a].get(k, 0) for k in CLASSES},
                }
                for a, cnt in sorted(by_agent.items())
            },
        }
        e0 = sum(v.get(Effect.LOCAL_READ.value, 0) for v in shell_by_agent.values())
        entry["what_if_shell_e0_pct"] = {
            "current": pct(e0, shell_total),
            **{k: pct(e0 + what_if[k], shell_total) for k in WHAT_IF},
        }
        if src != "claude_code":  # the owner's sessions: class shares only
            entry["unknown_shell_reasons_top"] = reasons.most_common(15)
        out[src] = entry
        print(f"{label}: {total:,} calls, {shell_total:,} shell, {time.time() - t0:.0f} s")

    lat.sort()
    latency = {
        "n": len(lat),
        "p50_us": round(lat[len(lat) // 2] / 1000, 2) if lat else None,
        "p99_us": round(lat[int(len(lat) * 0.99)] / 1000, 2) if lat else None,
        "max_us": round(lat[-1] / 1000, 2) if lat else None,
    }
    res = {
        "provenance": {
            "script": "scripts/effects_coverage.py",
            "git_commit": git_commit(),
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
        },
        "sources": out,
        "classify_shell_latency": latency,
    }
    dest = ROOT / "data" / "results" / "effects.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    md = ROOT / "docs" / "effects" / "coverage.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(render(res), encoding="utf-8")
    print(f"wrote {dest.relative_to(ROOT)} and {md.relative_to(ROOT)}")
    return 0


def render(res: dict[str, Any]) -> str:
    prov = res["provenance"]
    short = {e.value: e.value.split("_", 1)[0] for e in Effect}
    lines = [
        "# Effect-class coverage of real traces (day 8)",
        "",
        "Generated by `make effects` (`scripts/effects_coverage.py`); do not edit by hand. "
        f"Commit `{prov['git_commit']}`. Shell commands are classified by "
        "`lookahead.effects.shell`; other Claude Code tools by the registry; other scaffolds' "
        "non-shell tools keep their ingest label. Speculable = E0, E1 or E2 (before the "
        "policy's secret, taint, host and budget checks).",
        "",
        "| source | agent | calls | speculable % | shell calls | shell E0 % | shell E1 % | "
        "shell UNKNOWN % |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in res["sources"].values():
        for agent, a in s["by_agent"].items():
            sh, n = a["shell_classes"], a["shell_calls"]
            lines.append(
                f"| {s['label']} | {agent} | {a['calls']:,} | {a['speculable_pct']:.1f} | {n:,} | "
                f"{pct(sh['E0_LOCAL_READ'], n):.1f} | {pct(sh['E1_HERMETIC_COMPUTE'], n):.1f} | "
                f"{pct(sh['UNKNOWN'], n):.1f} |"
            )
    lines += ["", "### All tool calls by class", ""]
    lines += ["| source | " + " | ".join(short[c] for c in CLASSES) + " |"]
    lines += ["|---" * (len(CLASSES) + 1) + "|"]
    for s in res["sources"].values():
        tot: Counter[str] = Counter()
        for a in s["by_agent"].values():
            tot.update(a["classes"])
        n = sum(tot.values())
        lines.append(
            f"| {s['label']} | " + " | ".join(f"{pct(tot[c], n):.1f}%" for c in CLASSES) + " |"
        )
    for s in res["sources"].values():
        if "unknown_shell_reasons_top" not in s:
            continue
        lines += ["", f"### Top reasons a shell command is UNKNOWN: {s['label']}", ""]
        lines += ["| reason | commands |", "|---|---|"]
        n = s["shell_calls"]
        for reason, k in s["unknown_shell_reasons_top"]:
            lines.append(f"| {reason} | {k:,} ({pct(k, n):.1f}%) |")
    lines += [
        "",
        "### What-if: shell E0 share if two relaxations were made in full",
        "",
        "The classifier accepts only narrow forms of these (ADR 0033). "
        "`fd_dup_and_devnull` drops `2>&1`, "
        "`N>/dev/null` and `&>/dev/null`; `leading_cd` drops a leading `cd DIR &&`. Text-level "
        "rewrites, then the real classifier.",
        "",
        "| source | current | fd_dup_and_devnull | leading_cd | both |",
        "|---|---|---|---|---|",
    ]
    for s in res["sources"].values():
        w = s["what_if_shell_e0_pct"]
        lines.append(
            f"| {s['label']} | {w['current']:.1f}% | {w['fd_dup_and_devnull']:.1f}% | "
            f"{w['leading_cd']:.1f}% | {w['both']:.1f}% |"
        )
    lat = res["classify_shell_latency"]
    lines += [
        "",
        f"`classify_shell` latency over {lat['n']:,} real commands: p50 {lat['p50_us']} µs, "
        f"p99 {lat['p99_us']} µs, max {lat['max_us']} µs.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
