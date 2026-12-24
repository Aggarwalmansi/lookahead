"""Gateway overhead budget (PRD 10.5, day-10 acceptance): `make gateway`.

An MCP client from the official SDK makes calls over stdio, timed with
``time.perf_counter`` around each ``call_tool``. Five configurations:

1. ``direct``: client -> fake upstream (``tests/fixtures/mcp/fake_server.py``,
   tool ``echo``, which does no work: the zero-latency upstream).
2. ``gateway``: client -> ``lookahead gateway run`` -> the same upstream
   (mode ``on``, no predictor).
3. ``gateway+predictor``: as 2, with the newest predictor bundle in
   ``data/models`` (calibrated MIX), if present.
4. ``hit``: client -> gateway built-in ``read_file`` of the same file,
   served from the verified cache.
5. ``direct_read``: the same read executed by the gateway on every call
   (cache off), for comparison.

**Added latency** is the gateway's quantile minus the direct quantile, per
quantile. Each echo call carries a fresh argument, so nothing is cached.
The gateway's RSS is read from ``ps`` at the end.

Writes ``data/results/gateway_overhead.json`` and
``docs/gateway/overhead.md``.

    uv run python scripts/gateway_overhead.py [--n 10000]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests" / "fixtures" / "mcp" / "fake_server.py"


def q(xs: list[float], p: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(p * len(s)))]


def stats(xs: list[float]) -> dict[str, float]:
    return {
        "n": len(xs),
        "p50_ms": round(q(xs, 0.5) * 1e3, 4),
        "p99_ms": round(q(xs, 0.99) * 1e3, 4),
        "max_ms": round(max(xs) * 1e3, 4),
    }


def rss_kb(pattern: str) -> int | None:
    r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    pids = [p for p in r.stdout.split() if p.strip()]
    best = None
    for pid in pids:
        out = subprocess.run(["ps", "-o", "rss=", "-p", pid], capture_output=True, text=True)
        if out.stdout.strip():
            v = int(out.stdout.strip())
            best = v if best is None else max(best, v)
    return best


def handler_ms(home: Path) -> dict[str, Any]:
    """The gateway's own request-to-reply times, from its final metrics snapshot."""
    sid = (home / "sessions" / "latest").read_text().strip()
    data = json.loads((home / "sessions" / f"{sid}.metrics.json").read_text())
    return dict(data.get("handler_ms", {}))


async def timed(
    params: StdioServerParameters,
    tool: str,
    make_args: Any,
    n: int,
    warm: int = 200,
    probe: str | None = None,
) -> tuple[list[float], int | None]:
    times: list[float] = []
    rss = None
    # The handshake-era client, as when these numbers were first measured (ADR 0032).
    async with Client(params, mode="legacy", cache=None) as s:
        await s.list_tools()
        for i in range(n + warm):
            args = make_args(i)
            t0 = time.perf_counter()
            res = await s.call_tool(tool, args)
            dt = time.perf_counter() - t0
            if res.is_error:
                raise RuntimeError(f"{tool} failed: {res.content}")
            if i >= warm:
                times.append(dt)
        if probe:
            rss = rss_kb(probe)
    return times, rss


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10_000)
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="lookahead-gwbench-"))
    home, repo = tmp / "home", tmp / "repo"
    repo.mkdir(parents=True)
    (repo / "data.txt").write_text("x" * 4096)
    old = time.time() - 10
    os.utime(repo / "data.txt", (old, old))
    home.mkdir()
    (home / "config.toml").write_text('mode = "on"\n')
    from lookahead.gateway.config import save_all

    save_all(
        {str(repo.resolve()): {"fake": {"command": sys.executable, "args": [str(FAKE)]}}},
        home / "upstreams.toml",
    )
    env = {**os.environ, "LOOKAHEAD_HOME": str(home)}
    direct = StdioServerParameters(command=sys.executable, args=[str(FAKE)], env=env)

    def gw(extra: list[str]) -> StdioServerParameters:
        return StdioServerParameters(
            command=sys.executable,
            args=["-m", "lookahead.ui.cli", "gateway", "run", "--project", str(repo), *extra],
            env=env,
        )

    models = ROOT / "data" / "models"
    bundle = max(models.iterdir(), key=lambda p: p.stat().st_mtime) if models.is_dir() else None
    echo = lambda i: {"text": f"t{i}"}  # noqa: E731
    probe = f"gateway run --project {repo}"
    res: dict[str, Any] = {}
    t_direct, _ = asyncio.run(timed(direct, "echo", echo, args.n))
    t_gw, rss = asyncio.run(timed(gw([]), "fake__echo", echo, args.n, probe=probe))
    res["direct"], res["gateway"] = stats(t_direct), stats(t_gw)
    res["gateway_handler_ms"] = handler_ms(home)
    res["gateway_rss_mb"] = round(rss / 1024, 1) if rss else None
    if bundle is not None:
        t_pred, rss_p = asyncio.run(
            timed(gw(["--bundle", str(bundle)]), "fake__echo", echo, args.n, probe=probe)
        )
        res["gateway+predictor"] = stats(t_pred)
        res["gateway+predictor_rss_mb"] = round(rss_p / 1024, 1) if rss_p else None
    read = lambda i: {"path": "data.txt"}  # noqa: E731
    t_hit, _ = asyncio.run(timed(gw([]), "read_file", read, args.n))
    res["hit"] = stats(t_hit)
    res["hit_handler_ms"] = handler_ms(home)
    t_read, _ = asyncio.run(
        timed(gw([]), "read_file", lambda i: {"path": "data.txt", "offset": i % 2 + i}, args.n)
    )
    res["direct_read"] = stats(t_read)
    added = {
        p: round((q(t_gw, x) - q(t_direct, x)) * 1e3, 4)
        for p, x in (("p50_ms", 0.5), ("p99_ms", 0.99))
    }
    res["added_miss"] = added
    if bundle is not None:
        res["added_miss_with_predictor"] = {
            p: round((q(t_pred, x) - q(t_direct, x)) * 1e3, 4)
            for p, x in (("p50_ms", 0.5), ("p99_ms", 0.99))
        }
    res["acceptance"] = {
        "miss_added_p50_under_2ms": added["p50_ms"] < 2.0,
        "miss_added_p99_under_5ms": added["p99_ms"] < 5.0,
        "hit_p50_under_1ms (gateway handler)": res["hit_handler_ms"]["hit"]["p50"] < 1.0,
    }
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    res["provenance"] = {
        "script": "scripts/gateway_overhead.py",
        "git_commit": commit,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "machine": f"{platform.system()} {platform.machine()}",
        "n": args.n,
        "bundle": bundle.name if bundle else None,
    }
    (ROOT / "data" / "results").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "results" / "gateway_overhead.json").write_text(
        json.dumps(res, indent=2) + "\n"
    )
    p = res["provenance"]
    lines = [
        "# Gateway overhead (day 10)",
        "",
        "Generated by `make gateway` (`scripts/gateway_overhead.py`); do not edit by hand. "
        f"Commit `{p['git_commit']}`, {p['machine']}, Python {p['python']}, {p['n']:,} calls per "
        "row after 200 warm-up calls. Client: the official MCP SDK over stdio; times are client "
        "round trips. Upstream: a FastMCP `echo` that does no work.",
        "",
        "| configuration | p50 ms | p99 ms | max ms |",
        "|---|---|---|---|",
    ]
    for k in ("direct", "gateway", "gateway+predictor", "hit", "direct_read"):
        if k in res:
            s = res[k]
            lines.append(f"| {k} | {s['p50_ms']:.3f} | {s['p99_ms']:.3f} | {s['max_ms']:.3f} |")
    lines += [
        "",
        f"Added by the gateway on a miss: p50 {added['p50_ms']:.3f} ms, p99 "
        f"{added['p99_ms']:.3f} ms.",
    ]
    if "added_miss_with_predictor" in res:
        a = res["added_miss_with_predictor"]
        lines.append(
            f"With the predictor running after every call (bundle `{p['bundle']}`): "
            f"p50 {a['p50_ms']:.3f} ms, p99 {a['p99_ms']:.3f} ms."
        )
    hh = res["hit_handler_ms"].get("hit", {})
    gh = res["gateway_handler_ms"].get("miss", {})
    lines += [
        "",
        "Inside the gateway (request in to reply out, excluding the trace write): "
        f"hit p50 {hh.get('p50')} ms, p99 {hh.get('p99')} ms; miss (including the upstream "
        f"round trip) p50 {gh.get('p50')} ms, p99 {gh.get('p99')} ms.",
        "The client round trip includes the SDK's own cost, which the `direct` row shows "
        "for a server that does no work.",
    ]
    lines += [
        f"Gateway RSS: {res['gateway_rss_mb']} MB"
        + (
            f"; with the predictor loaded: {res['gateway+predictor_rss_mb']} MB."
            if "gateway+predictor_rss_mb" in res
            else "."
        )
        + " Resident memory is not repeatable on macOS; `scripts/gateway_memory.py` "
        "measures the footprint against the budget.",
        "",
        "| budget (PRD 10.5) | met |",
        "|---|---|",
    ]
    for k, v in res["acceptance"].items():
        lines.append(f"| {k} | **{v}** |")
    (ROOT / "docs" / "gateway").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "gateway" / "overhead.md").write_text("\n".join(lines) + "\n")
    print(json.dumps({k: v for k, v in res.items() if k != "provenance"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
