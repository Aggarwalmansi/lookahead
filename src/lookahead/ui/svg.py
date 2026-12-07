"""Tiny inline-SVG charts for the HTML report (no plotting dependency).

Every function returns a complete ``<svg>`` string. Text is escaped here;
colours come from CSS classes defined in the report template (``c-llm``,
``c-tool``, ``c-human``, ``c-over``, ``axis``, ``line``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from html import escape

SVG_NS = "http://www.w3.org/2000/svg"

#: (label, seconds, css class)
Part = tuple[str, float, str]


#: CSS for SVG files that stand alone (study figures): same classes as the
#: report template, plus series colours ``s0``..``s7``.
STANDALONE_CSS = (
    "text{font:12px system-ui,sans-serif;fill:#1d2430}"
    ".c-llm{fill:#3b6fd8}.c-tool{fill:#e8833a}.c-human{fill:#58a55c}.c-over{fill:#b9c0cc}"
    ".axis{stroke:#5b6577}.grid{stroke:#d9dee7}.line{fill:none;stroke:#3b6fd8;stroke-width:2}"
    ".s0{stroke:#3b6fd8;fill:#3b6fd8}.s1{stroke:#e8833a;fill:#e8833a}"
    ".s2{stroke:#58a55c;fill:#58a55c}.s3{stroke:#a2559c;fill:#a2559c}"
    ".s4{stroke:#c9a227;fill:#c9a227}.s5{stroke:#2a9d9d;fill:#2a9d9d}"
    ".s6{stroke:#d1495b;fill:#d1495b}.s7{stroke:#6b6b6b;fill:#6b6b6b}"
    "polyline.s0,polyline.s1,polyline.s2,polyline.s3,polyline.s4,polyline.s5,"
    "polyline.s6,polyline.s7{fill:none;stroke-width:2}"
)

_css: list[str] = [""]


def standalone(css: str = STANDALONE_CSS) -> None:
    """Embed ``css`` in every SVG made after this call (``""`` to stop)."""
    _css[0] = css


def _svg(w: float, h: float, title: str, body: str) -> str:
    style = f"<style>{_css[0]}</style>" if _css[0] else ""
    return (
        f'<svg xmlns="{SVG_NS}" viewBox="0 0 {w} {h}" width="100%" role="img" '
        f'aria-label="{escape(title)}"><title>{escape(title)}</title>{style}{body}</svg>'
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


def _legend(names: Sequence[str], x: float, y: float) -> list[str]:
    out = []
    for i, name in enumerate(names):
        yy = y + 16 * i
        out.append(
            f'<rect class="s{i % 8}" x="{_fmt(x)}" y="{_fmt(yy - 9)}" width="10" height="10"/>'
            f'<text x="{_fmt(x + 14)}" y="{_fmt(yy)}">{escape(name)}</text>'
        )
    return out


def cdf_multi(
    series: Mapping[str, Sequence[float]],
    title: str,
    x_label: str,
    log_x: bool = True,
    width: int = 720,
    height: int = 300,
) -> str:
    """Empirical CDFs of several series (up to 8), optional log10 x axis."""
    pad_l, pad_b, pad_t, pad_r = 40, 34, 10, 170
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    vals = [v for xs in series.values() for v in xs if (v > 0 or not log_x)]
    body = [
        f'<line class="axis" x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}"/>',
        f'<line class="axis" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}"/>',
        f'<text x="{pad_l + pw / 2}" y="{height - 4}" text-anchor="middle">'
        f"{escape(x_label)}</text>",
        f'<text x="4" y="{pad_t + 10}">1.0</text><text x="4" y="{pad_t + ph}">0</text>',
    ]
    if vals:
        tr = (lambda v: math.log10(v)) if log_x else (lambda v: v)
        lo, hi = tr(min(vals)), tr(max(vals))
        if log_x:
            lo, hi = math.floor(lo), math.ceil(hi)
        hi = max(hi, lo + 1e-9)

        def px(v: float) -> float:
            return pad_l + pw * (tr(v) - lo) / (hi - lo)

        if log_x:
            for e in range(int(lo), int(hi) + 1):
                x = pad_l + pw * (e - lo) / (hi - lo)
                body.append(
                    f'<line class="grid" x1="{_fmt(x)}" y1="{pad_t}" x2="{_fmt(x)}" '
                    f'y2="{pad_t + ph}"/><text x="{_fmt(x)}" y="{pad_t + ph + 14}" '
                    f'text-anchor="middle">{10.0**e:g}</text>'
                )
        for i, (_name, xs) in enumerate(series.items()):
            s = sorted(v for v in xs if (v > 0 or not log_x))
            if not s:
                continue
            n = len(s)
            pts = [f"{_fmt(px(s[0]))},{_fmt(pad_t + ph)}"]
            for j, v in enumerate(s):
                pts.append(f"{_fmt(px(v))},{_fmt(pad_t + ph * (1 - j / n))}")
                pts.append(f"{_fmt(px(v))},{_fmt(pad_t + ph * (1 - (j + 1) / n))}")
            body.append(f'<polyline class="s{i % 8}" points="{" ".join(pts)}"/>')
    body += _legend(list(series), width - pad_r + 16, pad_t + 12)
    return _svg(width, height, title, "".join(body))


def lines(
    series: Mapping[str, Sequence[float]],
    x_labels: Sequence[str],
    title: str,
    y_label: str,
    width: int = 720,
    height: int = 300,
    bottom: float = 0.0,
) -> str:
    """Line chart: one polyline per series over shared categorical x; the y
    axis runs from ``bottom`` to the largest value."""
    pad_l, pad_b, pad_t, pad_r = 44, 34, 10, 190
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    ys = [v for vs in series.values() for v in vs]
    top = max(ys) if ys else 1.0
    top = top if top > bottom else bottom + 1.0
    span = top - bottom
    n = max(len(x_labels) - 1, 1)
    body = [
        f'<line class="axis" x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}"/>',
        f'<line class="axis" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}"/>',
        f'<text x="4" y="{pad_t + 10}">{top:.2f}</text>'
        f'<text x="4" y="{pad_t + ph}">{bottom:g}</text>',
        f'<text x="{pad_l + pw / 2}" y="{height - 4}" text-anchor="middle">'
        f"{escape(y_label)}</text>",
    ]
    for j, lab in enumerate(x_labels):
        x = pad_l + pw * j / n
        body.append(
            f'<text x="{_fmt(x)}" y="{pad_t + ph + 14}" text-anchor="middle">{escape(lab)}</text>'
        )
    for i, vs in enumerate(series.values()):
        pts = " ".join(
            f"{_fmt(pad_l + pw * j / n)},{_fmt(pad_t + ph * (1 - (v - bottom) / span))}"
            for j, v in enumerate(vs)
        )
        body.append(f'<polyline class="s{i % 8}" points="{pts}"/>')
    body += _legend(list(series), width - pad_r + 16, pad_t + 12)
    return _svg(width, height, title, "".join(body))


def heatmap(labels: Sequence[str], matrix: Sequence[Sequence[float]], title: str) -> str:
    """Square heatmap of values in [0, 1] (darker = larger), labelled rows/cols."""
    cell, pad = 22, 110
    n = len(labels)
    size = pad + cell * n + 10
    body = []
    for i, lab in enumerate(labels):
        y = pad + i * cell
        body.append(
            f'<text x="{pad - 4}" y="{y + cell - 7}" text-anchor="end">{escape(lab)}</text>'
        )
        x = pad + i * cell + cell / 2
        body.append(
            f'<text transform="translate({_fmt(x + 4)},{pad - 4}) rotate(-60)">{escape(lab)}</text>'
        )
    for i, row in enumerate(matrix):
        for j, v in enumerate(row):
            if v <= 0:
                continue
            body.append(
                f'<rect x="{pad + j * cell}" y="{pad + i * cell}" width="{cell - 1}" '
                f'height="{cell - 1}" fill="#3b6fd8" fill-opacity="{_fmt(0.08 + 0.92 * v)}">'
                f"<title>{escape(labels[i])} -> {escape(labels[j])}: {v:.2f}</title></rect>"
            )
    return _svg(size + 80, size, title, "".join(body))


def bars_ci(
    groups: Sequence[str],
    series: Mapping[str, Sequence[tuple[float, float, float]]],
    title: str,
    y_label: str,
    width: int = 720,
    height: int = 300,
) -> str:
    """Grouped vertical bars on [0, 1] with 95% CI whiskers; ``series[name][g]``
    is ``(value, lo, hi)`` for group ``g``."""
    pad_l, pad_b, pad_t, pad_r = 44, 34, 10, 150
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    k = max(len(series), 1)
    gw = pw / max(len(groups), 1)
    bw = gw * 0.8 / k

    def py(v: float) -> float:
        return pad_t + ph * (1 - min(max(v, 0.0), 1.0))

    body = [
        f'<line class="axis" x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}"/>',
        f'<line class="axis" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}"/>',
        f'<text x="4" y="{pad_t + 10}">1.0</text><text x="4" y="{pad_t + ph}">0</text>',
        f'<text x="{pad_l + pw / 2}" y="{height - 4}" text-anchor="middle">'
        f"{escape(y_label)}</text>",
    ]
    for t in (0.25, 0.5, 0.75):
        body.append(
            f'<line class="grid" x1="{pad_l}" y1="{_fmt(py(t))}" x2="{pad_l + pw}" '
            f'y2="{_fmt(py(t))}"/>'
        )
    for g, lab in enumerate(groups):
        cx = pad_l + gw * (g + 0.5)
        body.append(
            f'<text x="{_fmt(cx)}" y="{pad_t + ph + 14}" text-anchor="middle">{escape(lab)}</text>'
        )
        for i, (name, vals) in enumerate(series.items()):
            if g >= len(vals):
                continue
            v, lo, hi = vals[g]
            x = pad_l + gw * g + gw * 0.1 + i * bw
            body.append(
                f'<rect class="s{i % 8}" x="{_fmt(x)}" y="{_fmt(py(v))}" width="{_fmt(bw * 0.9)}" '
                f'height="{_fmt(py(0) - py(v))}"><title>{escape(name)} {escape(lab)}: {v:.3f} '
                f"[{lo:.3f}, {hi:.3f}]</title></rect>"
            )
            xm = x + bw * 0.45
            body.append(
                f'<line class="axis" x1="{_fmt(xm)}" y1="{_fmt(py(lo))}" x2="{_fmt(xm)}" '
                f'y2="{_fmt(py(hi))}"/>'
            )
    body += _legend(list(series), width - pad_r + 16, pad_t + 12)
    return _svg(width, height, title, "".join(body))


def heatmap_rect(
    rows: Sequence[str],
    cols: Sequence[str],
    matrix: Sequence[Sequence[float | None]],
    title: str,
    vmax: float = 1.0,
) -> str:
    """Rectangular heatmap with the value printed in each cell (``None`` =
    not measured)."""
    cw, chh, pad_l, pad_t = 86, 30, 170, 96
    w = pad_l + cw * len(cols) + 10
    h = pad_t + chh * len(rows) + 10
    body = []
    for j, lab in enumerate(cols):
        x = pad_l + j * cw + cw / 2
        body.append(
            f'<text transform="translate({_fmt(x - 6)},{pad_t - 6}) rotate(-35)">'
            f"{escape(lab)}</text>"
        )
    for i, lab in enumerate(rows):
        y = pad_t + i * chh
        body.append(
            f'<text x="{pad_l - 6}" y="{y + chh / 2 + 4}" text-anchor="end">{escape(lab)}</text>'
        )
        for j, v in enumerate(matrix[i]):
            x = pad_l + j * cw
            if v is None:
                body.append(
                    f'<text x="{_fmt(x + cw / 2)}" y="{y + chh / 2 + 4}" '
                    f'text-anchor="middle">n/a</text>'
                )
                continue
            op = 0.06 + 0.9 * min(max(v / vmax, 0.0), 1.0)
            ink = "#ffffff" if op > 0.55 else "#1d2430"
            body.append(
                f'<rect x="{x}" y="{y}" width="{cw - 2}" height="{chh - 2}" fill="#3b6fd8" '
                f'fill-opacity="{_fmt(op)}"><title>{escape(lab)} -> {escape(cols[j])}: '
                f'{v:.3f}</title></rect><text x="{_fmt(x + cw / 2)}" y="{y + chh / 2 + 4}" '
                f'text-anchor="middle" style="fill:{ink}">{v:.3f}</text>'
            )
    return _svg(w, h, title, "".join(body))


def reliability(
    series: Mapping[str, Sequence[tuple[float, float]]],
    title: str,
    width: int = 420,
    height: int = 400,
    top: float = 1.0,
) -> str:
    """Reliability diagram: ``(mean predicted p, observed frequency)`` per bin
    for each series, with the diagonal; both axes on [0, ``top``]."""
    pad_l, pad_b, pad_t, pad_r = 44, 40, 10, 10
    leg_h = 16 * len(series) + 8
    ph = height - pad_t - pad_b - leg_h
    pw = width - pad_l - pad_r
    side = min(pw, ph)

    def px(v: float) -> float:
        return pad_l + side * min(max(v / top, 0.0), 1.0)

    def py(v: float) -> float:
        return pad_t + side * (1 - min(max(v / top, 0.0), 1.0))

    body = [
        f'<line class="axis" x1="{pad_l}" y1="{pad_t + side}" x2="{pad_l + side}" '
        f'y2="{pad_t + side}"/>',
        f'<line class="axis" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + side}"/>',
        f'<line class="grid" x1="{px(0)}" y1="{py(0)}" x2="{px(top)}" y2="{py(top)}"/>',
        f'<text x="4" y="{pad_t + 10}">{top:g}</text><text x="4" y="{pad_t + side}">0</text>',
        f'<text x="{pad_l + side}" y="{pad_t + side + 14}" text-anchor="end">{top:g}</text>',
        f'<text x="{pad_l + side / 2}" y="{pad_t + side + 28}" text-anchor="middle">'
        "predicted probability (bin mean)</text>",
    ]
    for i, pts in enumerate(series.values()):
        poly = " ".join(f"{_fmt(px(x))},{_fmt(py(y))}" for x, y in pts)
        body.append(f'<polyline class="s{i % 8}" points="{poly}"/>')
        for x, y in pts:
            body.append(f'<circle class="s{i % 8}" cx="{_fmt(px(x))}" cy="{_fmt(py(y))}" r="2.5"/>')
    body += _legend(list(series), pad_l, pad_t + side + 46)
    return _svg(width, height, title, "".join(body))


def scatter(
    points: Sequence[tuple[str, float, float]],
    title: str,
    x_label: str,
    y_label: str,
    width: int = 720,
    height: int = 360,
) -> str:
    """Labelled points ``(label, x, y)``, both axes from their minimum to their maximum."""
    pad_l, pad_b, pad_t, pad_r = 54, 40, 12, 24
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    xs = [x for _, x, _ in points] or [0.0, 1.0]
    ys = [y for _, _, y in points] or [0.0, 1.0]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    x1 = x1 if x1 > x0 else x0 + 1.0
    y1 = y1 if y1 > y0 else y0 + 1.0

    def px(v: float) -> float:
        return pad_l + pw * (v - x0) / (x1 - x0)

    def py(v: float) -> float:
        return pad_t + ph * (1 - (v - y0) / (y1 - y0))

    body = [
        f'<line class="axis" x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}"/>',
        f'<line class="axis" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}"/>',
        f'<text x="4" y="{pad_t + 10}">{y1:.3f}</text><text x="4" y="{pad_t + ph}">{y0:.3f}</text>',
        f'<text x="{pad_l}" y="{pad_t + ph + 14}">{x0:.3g}</text>'
        f'<text x="{pad_l + pw}" y="{pad_t + ph + 14}" text-anchor="end">{x1:.3g}</text>',
        f'<text x="{pad_l + pw / 2}" y="{height - 6}" text-anchor="middle">'
        f"{escape(x_label)}</text>",
        f'<text x="4" y="{pad_t + ph / 2}">{escape(y_label)}</text>',
    ]
    for i, (label, x, y) in enumerate(points):
        body.append(f'<circle class="s{i % 8}" cx="{_fmt(px(x))}" cy="{_fmt(py(y))}" r="4"/>')
        body.append(f'<text x="{_fmt(px(x) + 6)}" y="{_fmt(py(y) - 6)}">{escape(label)}</text>')
    return _svg(width, height, title, "".join(body))
