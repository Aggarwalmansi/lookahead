"""LLM-drafter baseline (PRD 8.2 "LLM" row): prompt and answer parsing.

A small LLM is shown the recent canonical tool history of a session (tool
names and statuses only, no arguments, paths or outputs) and asked for its
three most likely next tools. This module only builds the prompt and parses
the reply; ``scripts/llm_drafter.py`` sends it to a local Ollama server on
localhost, so no data leaves the machine.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from lookahead.predict.events import CLASSES, END, Call

HISTORY = 16
PROMPT_VERSION = 2
END_LABEL = "end_turn"
TOOLS: tuple[str, ...] = (*tuple(c for c in CLASSES if c != END), END_LABEL)


def _label(tool: str) -> str:
    return END_LABEL if tool == END else tool


def prompt(history: Sequence[Call], agent: str) -> str:
    # bullets, not numbers: a 1B model answered with line numbers (CORRECTIONS 32)
    lines = [
        f"- {_label(c.tool)}" + ("" if c.status == "ok" or c.is_end else f" ({c.status})")
        for c in history[-HISTORY:]
    ]
    shown = "\n".join(lines) if lines else "(no calls yet)"
    return (
        f"You predict the next action of a coding agent ({agent}).\n"
        f"Possible actions: {', '.join(TOOLS)}.\n"
        f"Most recent actions, oldest first:\n{shown}\n"
        "Answer with JSON only, using action names exactly as listed above: "
        '{"next": [three most likely next actions, most likely first]}'
    )


def parse(reply: str) -> list[str]:
    """Up to three valid tool classes (``<end>`` for end_turn), in order;
    unknown names are dropped. Tolerates code fences and extra prose."""
    names: list[str] = []
    m = re.search(r"\{.*\}", reply, flags=re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            raw = obj.get("next") if isinstance(obj, dict) else None
            if isinstance(raw, str):
                raw = [raw]
            if isinstance(raw, list):
                names = [str(x) for x in raw]
        except json.JSONDecodeError:
            names = []
    if not names:
        names = re.findall(r"[a-z_]+", reply.lower())
    out: list[str] = []
    for n in names:
        n = n.strip().lower()
        tool = END if n in (END_LABEL, END, "end") else n
        if tool in CLASSES and tool not in out:
            out.append(tool)
        if len(out) == 3:
            break
    return out
