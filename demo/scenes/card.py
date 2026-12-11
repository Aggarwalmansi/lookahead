"""Demo scene: text cards for the problem, the honest result and what's next.

Every number on the result card comes from the number registry
``docs/reproduce/numbers.json``, the same file the README and the paper
are rendered from.

Lines appear at the scene times given by ``--at``, a comma-separated list
of seconds, so they stay in step with the narration.

Usage::

    python demo/scenes/card.py problem|result|next [--at 0,5,12]
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from pathlib import Path

from rich.console import Console, Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

ROOT = Path(__file__).resolve().parents[2]
REPO_URL = "github.com/Aggarwalmansi/lookahead"
con = Console(highlight=False)
T0 = time.monotonic()


def wait_until(t: float) -> None:
    time.sleep(max(0.0, T0 + t - time.monotonic()))


def numbers() -> dict[str, dict[str, object]]:
    d: dict[str, dict[str, object]] = json.loads(
        (ROOT / "docs/reproduce/numbers.json").read_text()
    )["numbers"]
    return d


def bar(label: str, value: float, scale: float, text: str, style: str) -> Text:
    width = 50
    n = max(1, round(width * value / scale))
    t = Text(f"{label:<28}")
    t.append("█" * n, style=style)
    t.append(" " * (width - n + 2))
    t.append(text, style="bold")
    return t


def problem() -> list[RenderableType]:
    loop = Text()
    for word, style in (
        ("model thinks", "cyan"),
        ("calls a tool", "yellow"),
        ("waits", "red bold"),
        ("model thinks", "cyan"),
    ):
        if loop:
            loop.append("  →  ", style="dim")
        loop.append(word, style=style)
    return [
        Panel(
            Text.assemble(
                ("Lookahead\n", "bold"),
                ("speculative execution for AI coding agents", "italic"),
                justify="center",
            ),
            padding=(1, 4),
        ),
        Text("\nA coding agent is an in-order processor:\n", style="bold"),
        loop,
        Text("\n\nWhile a test runs, nothing else happens.", style="bold"),
        Text(
            "\nPredict the next tool call. Run it early. Return exactly the same answer.",
            style="green bold",
        ),
    ]


def result() -> list[RenderableType]:
    n = numbers()

    def v(k: str) -> float:
        return float(n[k]["raw"])  # type: ignore[arg-type]

    def t(k: str) -> str:
        return str(n[k]["text"])

    gain = v("sim.ceiling") - 1
    sim = Group(
        Text(f"Simulation: {t('sim.sessions')} sessions (gain over baseline)\n", style="bold"),
        bar("Amdahl ceiling", gain, gain, t("sim.ceiling"), "white"),
        bar("Lookahead (EV gate + MIX)", v("sim.speedup") - 1, gain, t("sim.speedup"), "green"),
    )
    live = Table(title=f"Live benchmark: {t('b1.tasks')} tasks", title_justify="left")
    for c in ("config", "median speedup", "95% CI", "hits"):
        live.add_column(c, justify="right" if c != "config" else "left")
    live.add_row(
        "learned predictor",
        t("b1.on.speedup"),
        f"[{t('b1.on.lo')}, {t('b1.on.hi')}]",
        t("b1.on.hits"),
    )
    live.add_row(
        "oracle predictor",
        t("b1.oracle.speedup"),
        f"[{t('b1.oracle.lo')}, {t('b1.oracle.hi')}]",
        t("b1.oracle.hits"),
    )
    pct = f"{100 * v('pred.MIX.exact'):.1f}%"
    return [
        Text("The honest result\n", style="bold underline"),
        sim,
        Group(Text(), live),
        Text(
            f"\nThe bottleneck: the exact call (tool + arguments) is ranked first only {pct} "
            "of the time.",
            style="yellow bold",
        ),
        Text("\nSource: docs/reproduce/numbers.json (make reproduce)", style="dim"),
    ]


def next_steps() -> list[RenderableType]:
    return [
        Text("What's next\n", style="bold underline"),
        Text("1. Verified-sandbox speculation for unknown commands: raise the safe ceiling"),
        Text("2. Argument prediction scored by the seconds it saves"),
        Text("3. Adaptive red-teaming of the exfiltration defence"),
        Text(
            f"\nFree and open source. Reproduce everything:  make reproduce\n{REPO_URL}",
            style="green bold",
        ),
    ]


CARDS: dict[str, Callable[[], list[RenderableType]]] = {
    "problem": problem,
    "result": result,
    "next": next_steps,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("card", choices=sorted(CARDS))
    ap.add_argument("--at", default="", help="comma-separated reveal times (s), one per block")
    ap.add_argument("--until", type=float, default=30.0, help="exit at this scene time (s)")
    args = ap.parse_args()
    blocks = CARDS[args.card]()
    at = [float(x) for x in args.at.split(",") if x] or [0.0] * len(blocks)
    at += [at[-1]] * (len(blocks) - len(at))
    con.clear()
    con.print()
    for t, b in zip(at, blocks, strict=False):
        wait_until(t)
        con.print(b)
    wait_until(args.until)  # hold the last frame until the recorder has finished
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
