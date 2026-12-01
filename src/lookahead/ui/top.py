"""``lookahead top``: a live view of the current gateway session (PRD 14.4).

Reads ``~/.lookahead/sessions/latest`` and that session's
``<id>.metrics.json`` (rewritten by the gateway after every call) and the
tail of its LTF file. Read-only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rich.console import Group
from rich.table import Table


def latest(sessions: Path) -> str | None:
    p = sessions / "latest"
    return p.read_text().strip() if p.exists() else None


def load(sessions: Path, session_id: str | None = None) -> dict[str, Any] | None:
    sid = session_id or latest(sessions)
    if not sid:
        return None
    p = sessions / f"{sid}.metrics.json"
    if not p.exists():
        return None
    data: dict[str, Any] = json.loads(p.read_text())
    calls: list[dict[str, Any]] = []
    ltf = sessions / f"{sid}.ltf.jsonl"
    if ltf.exists():
        for line in ltf.read_text().splitlines()[-200:]:
            rec = json.loads(line)
            if rec.get("record") == "step":
                calls += rec.get("tool_calls", [])
    data["recent"] = calls[-15:]
    return data


def render(data: dict[str, Any]) -> Group:
    m = data["metrics"]
    summary = Table(title=f"lookahead top: session {data['session_id'][:8]} ({data.get('mode')})")
    for col in ("calls", "eligible", "hits", "partial", "cache", "misses", "issued",
                "useful", "saved s", "wasted CPU s", "shadow cmp", "mismatches"):  # fmt: skip
        summary.add_column(col, justify="right")
    summary.add_row(
        str(m["real_calls"]), str(m["eligible_calls"]), str(m["hits"]), str(m["partial_hits"]),
        str(m["cache_hits"]), str(m["misses"]), str(m["speculations_issued"]), str(m["useful"]),
        f"{m['seconds_saved']:.2f}", f"{m['cpu_seconds_wasted']:.2f}",
        str(m["shadow_compared"]), str(m["shadow_mismatches"]),
    )  # fmt: skip
    recent = Table(title="recent calls")
    for col in ("#", "tool", "effect", "outcome", "ms", "bytes"):
        recent.add_column(col)
    for c in data.get("recent", []):
        ms = (c.get("t_end") or 0) - (c.get("t_start") or 0)
        spec = c.get("spec") or {}
        eff = c["effect"].split("_")[0]
        out = spec.get("outcome", "")
        recent.add_row(str(c["step_idx"]), c["tool_raw"], eff, out, f"{1000 * ms:.1f}",
                       str(c.get("output_bytes")))  # fmt: skip
    ups = Table(title="upstreams")
    for col in ("server", "tools", "breaker", "restarts", "hedges", "retries", "error"):
        ups.add_column(col)
    for n, u in (data.get("upstreams") or {}).items():
        ups.add_row(n, str(u["tools"]), u["breaker"], str(u["restarts"]), str(u["hedges"]),
                    str(u["retries"]), u.get("error") or "")  # fmt: skip
    return Group(summary, recent, ups)
