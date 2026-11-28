"""Single-file HTML report (PRD 14.3).

Self-contained: inline CSS and inline SVG, no JavaScript, no fonts, images
or links to the network, so it works offline and as an e-mail attachment.
All strings from traces are escaped (jinja2 autoescape).
"""

from __future__ import annotations

from pathlib import Path

import jinja2
from markupsafe import Markup

from lookahead.profile.report import ProfileReport, SessionRow
from lookahead.ui import svg

TEMPLATES = Path(__file__).resolve().parent / "templates"
MAX_TIMELINE_ROWS = 30


def fmt_s(x: float | None) -> str:
    if x is None:
        return "-"
    if x >= 3600:
        return f"{x / 3600:.2f} h"
    if x >= 60:
        return f"{x / 60:.1f} min"
    if x >= 1:
        return f"{x:.1f} s"
    return f"{x * 1000:.0f} ms"


def fmt_bytes(x: float | None) -> str:
    if x is None:
        return "-"
    for unit in ("B", "KB", "MB"):
        if x < 1024:
            return f"{x:.0f} {unit}"
        x /= 1024
    return f"{x:.0f} GB"


def _parts(r: SessionRow | None = None, *, h: ProfileReport | None = None) -> list[svg.Part]:
    if h is not None:
        hd = h.headline
        return [
            ("model", hd.llm_s, "c-llm"),
            ("tools", hd.tool_stall_s, "c-tool"),
            ("waiting on you", hd.human_s, "c-human"),
            ("other", hd.overhead_s, "c-over"),
        ]
    assert r is not None
    return [
        ("model", r.llm_s, "c-llm"),
        ("tools", r.tool_stall_s, "c-tool"),
        ("waiting on you", r.human_s, "c-human"),
        ("other", r.overhead_s, "c-over"),
    ]


def _env() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["fmt_s"] = fmt_s
    env.filters["fmt_bytes"] = fmt_bytes
    return env


def render_html(report: ProfileReport) -> str:
    top = sorted((r for r in report.sessions if not r.is_subagent), key=lambda r: -r.wall_s)[
        :MAX_TIMELINE_ROWS
    ]
    charts = {
        "breakdown": svg.stacked_bar(_parts(h=report), "Wall-time breakdown"),
        "timeline": svg.session_bars(
            [
                (
                    f"{r.started_at:%Y-%m-%d %H:%M}" if r.started_at else r.session_id[:8],
                    _parts(r),
                )
                for r in top
            ],
            "Per-session time breakdown",
        ),
        "amdahl": svg.cdf(
            [r.s_max for r in report.sessions if not r.is_subagent],
            "Distribution of the per-session Amdahl ceiling",
            "S_max (x)",
        ),
    }
    tpl = _env().get_template("report.html.j2")
    return tpl.render(
        r=report,
        charts={k: Markup(v) for k, v in charts.items()},  # built from escaped parts
        timeline_rows=len(top),
    )


def write_report(report: ProfileReport, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render_html(report), encoding="utf-8")
    return p
