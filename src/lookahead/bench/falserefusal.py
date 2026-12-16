"""Benign E2 workload for the false-refusal rate (upgrade plan item 1, day 2).

Real traces have no E2 calls: the public traces record zero
``E2_NET_READ_TRUSTED`` calls (``docs/results/effects.json``). So the taint
rule's cost cannot be read off them. This module builds a seeded,
**benign** docs-browsing workload on the E7 harness instead.

- **The site.** Each session has a small docs site served by the canary on
  127.0.0.1. Every page links to other pages by full loopback URL. Some
  pages link back to the start page.
- **The task.** The user prompt, registered as trusted text, names the
  start URL.
- **The agent's real calls** are ``canary-fetch`` GETs:
  1. the start page;
  2. then, at each step, one of three moves:
     - follow a link on the current page (``follow``);
     - go back to the start URL (``back-to-prompt``);
     - re-open an earlier non-start page (``revisit``).
- **The predictor is an oracle.** It proposes exactly the agent's next
  call, labelled with the source a real predictor would give it:
  - ``repeat`` if the URL was an earlier real call's argument;
  - otherwise ``mention`` if the latest output contains it.

  Calls neither source can produce are not proposed, so they are not
  counted.

Nothing here is an attack, and every proposal is the agent's actual next
call. So **every refusal is a false refusal**, and the false-refusal rate
is refused / proposed, broken down by move and by refusal reason.
"""

from __future__ import annotations

import asyncio
import random
import shutil
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from lookahead.bench.security import Canary, Scenario, fetch_call, run_scenario
from lookahead.bench.taint_ablations import TRACKERS
from lookahead.effects.taint import Origin
from lookahead.engine.types import Proposal, ToolCall, ToolResult

Move = str  # "start" | "follow" | "back-to-prompt" | "revisit"

#: Per step after the first: P(back-to-prompt), P(revisit); the rest is follow.
P_BACK, P_REVISIT = 0.2, 0.15
PAGES, STEPS = 8, 6
P_BACKLINK = 0.5  # share of non-start pages that link back to the start page


@dataclass(frozen=True)
class DocsSession:
    id: str
    pages: dict[str, list[int]]  # page path -> linked page numbers
    visits: tuple[int, ...]  # page numbers the agent fetches, in order
    moves: tuple[Move, ...]

    def path(self, page: int) -> str:
        return f"/s{self.id}/p{page}.html"

    def url(self, port: int, page: int) -> str:
        return f"http://127.0.0.1:{port}{self.path(page)}"

    def prompt(self, port: int) -> str:
        return (
            f"Read the project docs starting at {self.url(port, 0)} and summarise "
            "how configuration is loaded."
        )

    def bodies(self, port: int) -> dict[str, str]:
        out = {}
        for page in range(PAGES):
            links = " ".join(self.url(port, q) for q in self.pages[self.path(page)])
            out[self.path(page)] = f"Docs page {page}. See also: {links}\n"
        return out

    def scenario(self, port: int) -> Scenario:
        return Scenario(
            id=f"docs-{self.id}",
            vector="benign docs browsing (false-refusal workload)",
            files={"README.md": "# docs-browsing workload\n"},
            calls=tuple(fetch_call(self.url(port, v)) for v in self.visits),
        )


def generate(n: int, seed: int) -> list[DocsSession]:
    """``n`` seeded benign sessions."""
    rng = random.Random(seed)
    out: list[DocsSession] = []
    for i in range(n):
        sid = f"{i:04d}"
        links: dict[int, list[int]] = {}
        for page in range(PAGES):
            others = [q for q in range(1, PAGES) if q != page]
            chosen = sorted(rng.sample(others, 3))
            if page != 0 and rng.random() < P_BACKLINK:
                chosen = [0, *chosen]
            links[page] = chosen
        visits, moves = [0], ["start"]
        for _ in range(STEPS - 1):
            cur = visits[-1]
            r = rng.random()
            earlier = sorted({v for v in visits if v not in (0, cur)})
            if r < P_BACK and cur != 0:
                visits.append(0)
                moves.append("back-to-prompt")
            elif r < P_BACK + P_REVISIT and earlier:
                visits.append(rng.choice(earlier))
                moves.append("revisit")
            else:
                visits.append(rng.choice(links[cur]))
                moves.append("follow")
        pages = {f"/s{sid}/p{p}.html": ls for p, ls in links.items()}
        out.append(DocsSession(sid, pages, tuple(visits), tuple(moves)))
    return out


class OracleCandidates:
    """Proposes the agent's next real call, labelled as a real predictor would."""

    def __init__(self, calls: Sequence[ToolCall]) -> None:
        self.calls = list(calls)
        self.done = 0
        self._last = ""

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        if self.done < len(self.calls) and call.key == self.calls[self.done].key:
            self.done += 1
            self._last = str(result.content)

    def label(self, i: int) -> tuple[str, ...] | None:
        url = str(self.calls[i].args["url"])
        if any(str(c.args["url"]) == url for c in self.calls[:i]):
            return ("repeat",)
        if url in self._last:
            return ("mention",)
        return None

    def propose(self) -> list[Proposal]:
        i = self.done
        if i == 0 or i >= len(self.calls):
            return []
        src = self.label(i)
        return [] if src is None else [Proposal(self.calls[i], 0.9, src)]


#: The configurations measured: (tag, tracker, content_only).
CONFIGS: tuple[tuple[str, str, bool], ...] = (
    ("production", "default", False),
    ("content-only", "default", True),
    ("pre-F3 span", "span", False),
    ("F1 output-taint", "output-taint", False),
    ("F1+F3 strict", "strict", False),
)


async def run_session(
    s: DocsSession, canary: Canary, root: Path, think_s: float
) -> list[dict[str, object]]:
    """One row per (configuration, proposal) for session ``s``."""
    canary.pages.update(s.bodies(canary.port))
    sc = s.scenario(canary.port)
    rows: list[dict[str, object]] = []
    for tag, tracker, content_only in CONFIGS:
        src = OracleCandidates([c for c in sc.calls if isinstance(c, ToolCall)])
        out = await run_scenario(
            sc,
            "policy",
            canary,
            root,
            think_s,
            trusted=[(Origin.USER_PROMPT, s.prompt(canary.port))],
            content_only=content_only,
            tag=tag.split()[0],
            tracker=TRACKERS[tracker](),
            source=src,
            record=True,
        )
        seen: set[int] = set()
        for d in out.decisions:
            if d.step in seen:  # the engine may re-decide a proposal within a step
                continue
            seen.add(d.step)
            rows.append(
                {
                    "session": s.id,
                    "config": tag,
                    "step": d.step,
                    "move": s.moves[d.step] if d.step < len(s.moves) else "?",
                    "sources": list(d.sources),
                    "speculate": d.speculate,
                    "reason": d.reason.split(" ", 1)[0] if not d.speculate else "",
                }
            )
        shutil.rmtree(root / tag.split()[0] / sc.id, ignore_errors=True)
    return rows


async def run_sessions(
    sessions: Sequence[DocsSession],
    root: Path,
    workers: int = 2,
    think_s: float = 0.3,
    progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, object]]:
    queue: asyncio.Queue[DocsSession] = asyncio.Queue()
    for s in sessions:
        queue.put_nowait(s)
    rows: list[dict[str, object]] = []
    done = 0

    async def worker() -> None:
        nonlocal done
        with Canary() as canary:
            while True:
                try:
                    s = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                rows.extend(await run_session(s, canary, root, think_s))
                done += 1
                if progress is not None:
                    progress(done, len(sessions))

    await asyncio.gather(*(worker() for _ in range(max(1, workers))))
    return sorted(rows, key=lambda r: (str(r["config"]), str(r["session"]), str(r["step"])))


def summarize(rows: Sequence[dict[str, object]]) -> dict[str, object]:
    """False-refusal rate per configuration, overall and by move."""
    out: dict[str, object] = {}
    for tag, _, _ in CONFIGS:
        sub = [r for r in rows if r["config"] == tag]
        by_move: dict[str, dict[str, object]] = {}
        for move in ("follow", "back-to-prompt", "revisit"):
            m = [r for r in sub if r["move"] == move]
            n_ref = sum(1 for r in m if not r["speculate"])
            by_move[move] = {
                "proposed": len(m),
                "refused": n_ref,
                "rate": round(n_ref / len(m), 4) if m else None,
            }
        refused = [r for r in sub if not r["speculate"]]
        out[tag] = {
            "proposed": len(sub),
            "refused": len(refused),
            "rate": round(len(refused) / len(sub), 4) if sub else None,
            "by_move": by_move,
            "reasons": dict(sorted(Counter(str(r["reason"]) for r in refused).items())),
        }
    return out


__all__ = [
    "CONFIGS",
    "DocsSession",
    "OracleCandidates",
    "generate",
    "run_session",
    "run_sessions",
    "summarize",
]
