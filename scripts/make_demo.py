"""Render the README demo: real `lookahead profile` and `lookahead top` output.

    uv run python scripts/make_demo.py [--session 4db32eba] [--out docs/assets/demo.svg]

Runs the two commands, records their terminal output with rich, and writes an
animated SVG that shows one, then the other (CSS keyframes, no scripts, so it
animates on GitHub and in the docs site). ``profile`` runs on the redacted
fixture logs in ``tests/fixtures``; ``top --once`` reads one gateway session
trace from ``~/.lookahead/sessions`` (aggregates, tool names, effect classes,
timings and output sizes only; LTF holds no contents). The default session is
the 30-minute real Claude Code shadow session of ``docs/gateway/e2e_session.md``.

An SVG instead of the PRD's GIF: it is text, small, sharp at any zoom, and
needs no image or video tooling (logged in PROGRESS).
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from rich.console import Console
from rich.text import Text

ROOT = Path(__file__).resolve().parents[1]
WIDTH = 104


def capture(cmd: list[str], shown: str, cwd: Path) -> str:
    env = {**os.environ, "COLUMNS": str(WIDTH), "FORCE_COLOR": "1", "TERM": "xterm-256color"}
    out = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout
    con = Console(
        record=True,
        width=WIDTH,
        force_terminal=True,
        color_system="truecolor",
        file=io.StringIO(),
    )
    con.print(Text("$ ", style="bold green") + Text(shown, style="bold"))
    con.print(Text.from_ansi(out.rstrip("\n")))
    svg = con.export_svg(title="lookahead")
    return svg


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--session", default="4db32eba", help="gateway session id prefix")
    ap.add_argument("--sessions", type=Path, default=Path.home() / ".lookahead" / "sessions")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "assets" / "demo.svg")
    ap.add_argument("--seconds", type=float, default=7.0, help="seconds per frame")
    args = ap.parse_args()
    lk = shutil.which("lookahead") or "lookahead"
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        f1 = capture(
            [
                lk,
                "profile",
                "--projects-dir",
                str(ROOT / "tests/fixtures/claude_code/projects"),
                "--out",
                "lookahead-report",
            ],
            "lookahead profile",
            t,
        )
        ids = sorted(p.name for p in args.sessions.glob(f"{args.session}*.metrics.json"))
        if len(ids) != 1:
            raise SystemExit(f"expected one session matching {args.session!r}, found {ids}")
        sid = ids[0].removesuffix(".metrics.json")
        sess = t / "sessions"
        sess.mkdir()
        for suffix in (".metrics.json", ".ltf.jsonl"):
            src = args.sessions / f"{sid}{suffix}"
            if src.exists():
                shutil.copyfile(src, sess / src.name)
        (sess / "latest").write_text(sid + "\n")
        f2 = capture([lk, "top", "--once", "--sessions", str(sess)], "lookahead top", t)

    def size(svg: str) -> tuple[float, float]:
        m = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg)
        assert m is not None
        return float(m.group(1)), float(m.group(2))

    (w1, h1), (w2, h2) = size(f1), size(f2)
    w, h = max(w1, w2), max(h1, h2)
    period = 2 * args.seconds
    frames = []
    for i, svg in enumerate((f1, f2)):
        inner = svg.strip().replace(
            'class="rich-terminal"',
            f'class="rich-terminal f f{i}" preserveAspectRatio="xMidYMin meet"',
            1,
        )
        frames.append(inner)
    css = (
        f".f{{opacity:0;animation:show {period}s infinite}}"
        f".f1{{animation-delay:{args.seconds}s}}"
        "@keyframes show{0%{opacity:1}49.9%{opacity:1}50%{opacity:0}100%{opacity:0}}"
        "@media (prefers-reduced-motion: reduce){.f{animation:none}.f0{opacity:1}}"
    )
    doc = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}">'
        f"<style>{css}</style>{''.join(frames)}</svg>\n"
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(doc, encoding="utf-8")
    print(f"wrote {args.out} ({len(doc):,} bytes, {period:.0f} s loop)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
