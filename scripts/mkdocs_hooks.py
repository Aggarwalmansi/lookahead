"""MkDocs hook: add the showcase page's two built files to the site.

``showcase/lookahead.zip`` holds the parts of the package the page's checker
imports, straight from ``src/``, so the page always runs the current safety
code. ``showcase/demo.mp4`` is the 60-second demo.
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PARTS = ("__init__.py", "clock.py", "ltf", "effects")


def checker_files() -> list[Path]:
    """Package files the checker needs, sorted, relative to ``src/``."""
    pkg = ROOT / "src" / "lookahead"
    found = [p for part in PARTS for p in ([pkg / part, *(pkg / part).rglob("*")])]
    return sorted(p.relative_to(ROOT / "src") for p in found if p.suffix in (".py", ".yaml"))


def write_zip(dest: Path) -> None:
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in checker_files():
            z.write(ROOT / "src" / rel, rel.as_posix())


def on_post_build(config: Any, **_: Any) -> None:
    out = Path(config["site_dir"]) / "showcase"
    write_zip(out / "lookahead.zip")
    shutil.copyfile(ROOT / "demo" / "lookahead_demo_60s.mp4", out / "demo.mp4")
