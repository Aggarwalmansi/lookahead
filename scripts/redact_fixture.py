"""Redact a real Claude Code session log into a test fixture (PRD 5.1, 16.2).

    uv run python scripts/redact_fixture.py SRC.jsonl DST.jsonl [--max-text 4096]

See ``lookahead.ingest.redact`` for exactly what is kept. Always inspect the
output (and run ``pytest tests/unit/test_redact.py``) before committing it.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from lookahead.ingest.redact import redact_file


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--max-text", type=int, default=4096)
    a = ap.parse_args()
    n = redact_file(a.src, a.dst, max_text=a.max_text)
    print(f"wrote {n} records to {a.dst}")


if __name__ == "__main__":
    main()
