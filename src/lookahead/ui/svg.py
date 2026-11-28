"""Tiny inline-SVG charts for the HTML report (no plotting dependency).

Every function returns a complete ``<svg>`` string. Text is escaped here;
colours come from CSS classes defined in the report template (``c-llm``,
``c-tool``, ``c-human``, ``c-over``, ``axis``, ``line``).
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

SVG_NS = "http://www.w3.org/2000/svg"

#: (label, seconds, css class)
Part = tuple[str, float, str]


def _svg(w: int, h: int, title: str, body: str) -> str:
    return (
        f'<svg xmlns="{SVG_NS}" viewBox="0 0 {w} {h}" width="100%" role="img" '
        f'aria-label="{escape(title)}"><title>{escape(title)}</title>{body}</svg>'
    )


def _fmt(x: float) -> str:
    return f"{x:.4g}"


def stacked_bar(parts: Sequence[Part], title: str, width: int = 720) -> str:
    """One horizontal 100% bar with a legend underneath."""
    total = sum(max(p[1], 0.0) for p in parts)
    h_bar, h = 28, 64
    x = 0.0
    body = []
    for label, secs, cls in parts:
        w = width * secs / total if total > 0 else 0.0
        if w > 0:
            pct = 100 * secs / total
            body.append(
                f'<rect class="{cls}" x="{_fmt(x)}" y="0" width="{_fmt(w)}" height="{h_bar}">'
                f"<title>{escape(label)}: {pct:.1f}%</title></rect>"
            )
        x += w
    lx = 0
    for label, secs, cls in parts:
        pct = 100 * secs / total if total > 0 else 0.0
        text = f"{label} {pct:.1f}%"
        body.append(
            f'<rect class="{cls}" x="{lx}" y="{h_bar + 14}" width="12" height="12"/>'
            f'<text x="{lx + 16}" y="{h_bar + 24}">{escape(text)}</text>'
        )
        lx += 16 + 8 * len(text) + 18
    return _svg(width, h, title, "".join(body))


def session_bars(rows: Sequence[tuple[str, Sequence[Part]]], title: str, width: int = 720) -> str:
    """One 100% stacked bar per session, labelled on the left."""
    label_w, row_h, gap = 150, 16, 6
    bar_w = width - label_w
    h = max(1, len(rows)) * (row_h + gap)
    body = []
    for i, (label, parts) in enumerate(rows):
        y = i * (row_h + gap)
        body.append(f'<text x="0" y="{y + row_h - 3}">{escape(label)}</text>')
        total = sum(max(p[1], 0.0) for p in parts)
        x = float(label_w)
        for name, secs, cls in parts:
            w = bar_w * secs / total if total > 0 else 0.0
            if w > 0:
                body.append(
                    f'<rect class="{cls}" x="{_fmt(x)}" y="{y}" width="{_fmt(w)}" '
                    f'height="{row_h}"><title>{escape(name)}: {secs:.1f} s</title></rect>'
                )
            x += w
    return _svg(width, h, title, "".join(body))


def cdf(xs: Sequence[float], title: str, x_label: str, width: int = 720, height: int = 220) -> str:
    """Empirical CDF as a step line, linear x axis from min(1, xs) to max(xs)."""
    pad_l, pad_b, pad_t, pad_r = 40, 30, 10, 10
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    body = [
        f'<line class="axis" x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}"/>',
        f'<line class="axis" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}"/>',
        f'<text x="{pad_l + pw / 2}" y="{height - 4}" text-anchor="middle">'
        f"{escape(x_label)}</text>",
        f'<text x="4" y="{pad_t + 10}">1.0</text><text x="4" y="{pad_t + ph}">0</text>',
    ]
    s = sorted(xs)
    if s:
        lo = min(1.0, s[0])
        hi = max(s[-1], lo + 1e-9)

        def px(v: float) -> float:
            return pad_l + pw * (v - lo) / (hi - lo)

        def py(p: float) -> float:
            return pad_t + ph * (1 - p)

        pts = [f"{_fmt(px(lo))},{_fmt(py(0))}"]
        n = len(s)
        for i, v in enumerate(s):
            pts.append(f"{_fmt(px(v))},{_fmt(py(i / n))}")
            pts.append(f"{_fmt(px(v))},{_fmt(py((i + 1) / n))}")
        body.append(f'<polyline class="line" points="{" ".join(pts)}"/>')
        body.append(f'<text x="{pad_l}" y="{pad_t + ph + 14}">{lo:.2f}</text>')
        body.append(
            f'<text x="{pad_l + pw}" y="{pad_t + ph + 14}" text-anchor="end">{hi:.2f}</text>'
        )
    return _svg(width, height, title, "".join(body))
