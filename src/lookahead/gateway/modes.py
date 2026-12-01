"""``lookahead mode off|shadow|on`` (PRD 7.5, ADR 0010).

Switching to ``on`` requires zero shadow mismatches in every recorded
gateway session (``~/.lookahead/sessions/*.metrics.json``) and at least
one shadow comparison, unless ``--force``. Only the top-level ``mode``
line of the config file is changed; the rest of the file is kept.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

MODES = ("off", "shadow", "on")
_LINE = re.compile(r'^mode\s*=\s*"[^"]*"\s*$', re.M)


class ModeError(RuntimeError):
    pass


def shadow_record(sessions: Path) -> tuple[int, int]:
    """(comparisons, mismatches) over all recorded gateway sessions."""
    compared = mismatched = 0
    for p in sorted(sessions.glob("*.metrics.json")) if sessions.exists() else []:
        m = json.loads(p.read_text()).get("metrics", {})
        compared += int(m.get("shadow_compared", 0))
        mismatched += int(m.get("shadow_mismatches", 0))
    return compared, mismatched


def set_mode(value: str, config: Path, sessions: Path, force: bool = False) -> str:
    if value not in MODES:
        raise ModeError(f"mode must be one of {', '.join(MODES)}")
    if value == "on" and not force:
        compared, bad = shadow_record(sessions)
        if bad:
            raise ModeError(f"{bad} shadow mismatch(es) recorded; fix them or use --force")
        if compared == 0:
            raise ModeError("no shadow comparisons recorded yet; run in shadow mode first")
    line = f'mode = "{value}"'
    text = config.read_text() if config.exists() else ""
    # A new top-level key must come before the first table.
    text = _LINE.sub(line, text, count=1) if _LINE.search(text) else line + "\n" + text
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text)
    return f"mode set to {value} in {config}"
