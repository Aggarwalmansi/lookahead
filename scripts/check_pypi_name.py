"""Check whether candidate PyPI project names are free (PRD 14.2, day 1).

Queries the public PyPI JSON API (read-only, no data sent beyond the names).
Exit code 0 if the first candidate is free.

    uv run python scripts/check_pypi_name.py lookahead-agent lookahead-ai
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime


def status(name: str) -> int:
    req = urllib.request.Request(
        f"https://pypi.org/pypi/{name}/json", headers={"User-Agent": "lookahead-name-check"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return int(r.status)
    except urllib.error.HTTPError as e:
        return e.code


def main(names: list[str]) -> int:
    print(f"checked_at={datetime.now(UTC).isoformat(timespec='seconds')}")
    results = {}
    for n in names:
        code = status(n)
        results[n] = code
        print(f"{n}: {'FREE' if code == 404 else 'TAKEN' if code == 200 else f'HTTP {code}'}")
    return 0 if results.get(names[0]) == 404 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["lookahead-agent", "lookahead-ai"]))
