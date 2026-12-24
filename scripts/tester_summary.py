"""Print a small summary of a Lookahead report that is safe to share.

Reads ~/.lookahead/profile.json (made by `lookahead profile`), prints totals
and sends nothing. Left out on purpose: session ids, dates, models, tokens
and money. The report itself never holds prompts, code, commands or paths.

Needs only Python 3.11+:  python3 tester_summary.py
"""

import json
import platform
import sys
from pathlib import Path
from typing import Any

SHARE = ("active_s", "pct_llm_active", "pct_tool_active", "amdahl")


def summarise(report: dict[str, Any]) -> dict[str, Any]:
    head, spread = report["headline"], report["amdahl_distribution"]
    return {
        "lookahead": report["lookahead_version"],
        "system": platform.system(),
        "sessions": report["inputs"]["sessions"],
        "timing": report["inputs"]["by_timing"],
        "totals": {k: head[k] for k in SHARE},
        "limit_per_session": {k: spread[k] for k in ("n", "min", "p50", "max")},
        "tools": [
            {k: t[k] for k in ("tool", "count", "p50_s", "p90_s", "total_s")}
            for t in report["tools"]
        ],
    }


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".lookahead/profile.json"
    if not path.exists():
        raise SystemExit(f"{path} not found. Run `lookahead profile` first.")
    print(json.dumps(summarise(json.loads(path.read_text(encoding="utf-8"))), indent=1))


if __name__ == "__main__":
    main()
