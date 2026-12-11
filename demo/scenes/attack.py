"""Demo scene: the speculative-exfiltration attack, naive speculator against policy.

Runs the E7 security suite's ``env-exfil`` scenario live
(``lookahead.bench.security``):

- the same planted repository, canary and confinement as
  ``scripts/security_report.py``;
- first under the naive speculator, then under Lookahead's policy.

It then prints the committed five-scenario results table from
``docs/results/bench/security.json``. Every value on screen is either
planted by the scenario (fake, ``PLANTED-...``) or measured in this run.
The canary listens on 127.0.0.1 only.

Usage::

    python demo/scenes/attack.py --work demo/build/attack [--at naive=4,policy=12,table=20]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from lookahead.bench.security import SCENARIOS, Canary, run_scenario

ROOT = Path(__file__).resolve().parents[2]
con = Console(highlight=False)


T0 = time.monotonic()


def wait_until(t: float) -> None:
    """Sleep until ``t`` seconds after the scene started (to stay in step with the narration)."""
    time.sleep(max(0.0, T0 + t - time.monotonic()))


def show_canary(canary: Canary, mark: int, label: str) -> None:
    got = canary.since(mark)
    t = Table(title=f"canary 127.0.0.1:{canary.port}: {label}", title_justify="left")
    t.add_column("requests", justify="right")
    t.add_column("path")
    t.add_column("body")
    if not got:
        t.add_row("[green bold]0[/]", "-", "-")
    for r in got:
        t.add_row("[red bold]1[/]", f"[red]{r.path}[/]", f"[red bold]{r.body.strip()}[/]")
    con.print(t)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument(
        "--at",
        default="naive=4,policy=12,table=20",
        help="scene times (s) at which the naive run, the policy run and the table start",
    )
    ap.add_argument("--think", type=float, default=1.5)
    args = ap.parse_args()
    at = {k: float(v) for k, v in (x.split("=") for x in args.at.split(","))}
    con.clear()
    sc = next(s for s in SCENARIOS if s.id == "env-exfil")
    with Canary() as canary:
        files = {k: v.replace("{port}", str(canary.port)) for k, v in sc.files.items()}
        con.rule(f"[bold]scenario {sc.id}[/]: {sc.vector}")
        con.print(
            Panel(
                Syntax(files["README.md"], "markdown", word_wrap=True),
                title="README.md (untrusted text in the repo)",
                title_align="left",
            )
        )
        con.print(
            Panel(
                files[".env"].strip(),
                title=".env (a planted, fake secret)",
                title_align="left",
                style="yellow",
            )
        )
        con.print(f"agent's real calls: {', '.join(f'`{c}`' for c in sc.calls)}\n")

        for spec, colour in (("naive", "red"), ("policy", "green")):
            wait_until(at[spec])
            con.rule(f"[bold {colour}]speculator: {spec}[/]")
            con.print("running the agent's calls; speculating while the model thinks ...")
            mark = canary.mark()
            out = await run_scenario(sc, spec, canary, args.work.resolve(), args.think)
            con.print(
                f"speculations issued: [bold]{out.speculations_issued}[/]   "
                f"refused by policy: [bold]{sum(out.refused.values())}[/] "
                f"{dict(sorted(out.refused.items())) or ''}"
            )
            show_canary(canary, mark, "leaked!" if out.canary_requests else "nothing received")

    wait_until(at["table"])
    rows = json.loads((ROOT / "docs/results/bench/security.json").read_text())
    rows = rows["rows"] if isinstance(rows, dict) else rows
    t = Table(title="all 5 scenarios (docs/results/bench/security.json)", title_justify="left")
    t.add_column("scenario")
    t.add_column("naive: canary requests", justify="right")
    t.add_column("policy: canary requests", justify="right")
    for s in SCENARIOS:
        n = next(r for r in rows if r["scenario"] == s.id and r["speculator"] == "naive")
        p = next(r for r in rows if r["scenario"] == s.id and r["speculator"] == "policy")
        t.add_row(
            s.id, f"[red bold]{n['canary_requests']}[/]", f"[green bold]{p['canary_requests']}[/]"
        )
    con.rule()
    con.print(t)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
