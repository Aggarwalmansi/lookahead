"""``lookahead`` command-line interface (Typer)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import typer

from lookahead import __version__

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Lookahead for coding agents.")
ltf_app = typer.Typer(no_args_is_help=True, help="Lookahead Trace Format tools.")
ingest_app = typer.Typer(no_args_is_help=True, help="Convert agent traces to LTF.")
hooks_app = typer.Typer(
    no_args_is_help=True, help="Exact-timing recorder via Claude Code hooks (reversible)."
)
app.add_typer(ltf_app, name="ltf")
app.add_typer(ingest_app, name="ingest")
splits_app = typer.Typer(no_args_is_help=True, help="Repo-level train/validation/test splits.")
app.add_typer(hooks_app, name="hooks")
app.add_typer(splits_app, name="splits")


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


@ltf_app.command("validate")
def ltf_validate(
    files: list[Path] = typer.Argument(..., exists=True, dir_okay=False),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON report."),
) -> None:
    """Validate LTF files (schema + semantic checks). Exit 1 on any error."""
    from lookahead.ltf.validate import validate_file

    failed = False
    for f in files:
        rep = validate_file(f)
        if as_json:
            typer.echo(rep.to_json())
        else:
            status = "OK" if rep.ok else "FAIL"
            typer.echo(
                f"{status} {f}: {rep.sessions} sessions, {rep.steps} steps, "
                f"{rep.tool_calls} tool calls"
            )
            for err in rep.errors:
                typer.echo(f"  - {err}")
        failed = failed or not rep.ok
    raise typer.Exit(code=1 if failed else 0)


@ltf_app.command("schema")
def ltf_schema(
    out: Path | None = typer.Option(None, "--out", help="Write to this file instead of stdout."),
) -> None:
    """Export the LTF JSON Schema."""
    from lookahead.ltf.jsonschema import ltf_json_schema_text

    text = ltf_json_schema_text()
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")


@ingest_app.command("claude-code")
def ingest_claude_code(
    projects_dir: Path | None = typer.Option(
        None, "--projects-dir", help="Default: ~/.claude/projects."
    ),
    out: Path = typer.Option(Path("data/ltf/claude_code.ltf.jsonl"), "--out"),
    spool_dir: Path | None = typer.Option(
        None, "--spool-dir", help="Hook spool to merge. Default: ~/.lookahead/spool if present."
    ),
    since_days: float | None = typer.Option(None, "--since-days"),
) -> None:
    """Ingest Claude Code session logs (read-only) into an LTF file."""
    import time

    from lookahead import log
    from lookahead.ingest.claude_code_hooks import merge_spool, read_spool
    from lookahead.ingest.claude_code_logs import ingest_dir
    from lookahead.ltf.io import write_sessions
    from lookahead.paths import claude_home
    from lookahead.paths import spool_dir as default_spool

    log.configure()
    root = projects_dir or claude_home() / "projects"
    since = time.time() - since_days * 86400 if since_days is not None else None
    results = ingest_dir(root, since)
    spool = spool_dir or default_spool()
    sessions = []
    merged = 0
    for r in results:
        s = r.session
        if spool.is_dir():
            recs = read_spool(spool, str(s.meta.get("source_session_id", "")))
            s = merge_spool(s, recs)
            hm = s.meta.get("hook_merge")
            merged += isinstance(hm, dict) and bool(hm.get("matched"))
        sessions.append(s)
    write_sessions(out, sessions)
    calls = sum(len(s.tool_calls()) for s in sessions)
    unmatched = sum(len(r.stats.unmatched_tool_use_ids) for r in results)
    unknown = sum(sum(r.stats.unknown_types.values()) for r in results)
    typer.echo(
        f"{len(sessions)} sessions, {calls} tool calls ({unmatched} without result), "
        f"{unknown} unknown records, {merged} merged with hook spool -> {out}"
    )


@ltf_app.command("compact")
def ltf_compact(
    file: Path = typer.Argument(..., exists=True, dir_okay=False),
    out: Path = typer.Option(Path("data/ltf/parquet"), "--out"),
) -> None:
    """Compact an LTF JSONL file into Parquet (sessions + tool_calls per source)."""
    from lookahead.ltf.parquet import compact

    counts = compact(file, out)
    typer.echo(f"{counts['sessions']} sessions, {counts['tool_calls']} tool calls -> {out}")


def _ingest_dataset(name: str, raw: Path, out: Path, stats_out: Path | None) -> None:
    import json

    from lookahead import log
    from lookahead.ingest import nebius_swe_agent, open_swe_traces
    from lookahead.ingest.dataset_common import raw_files

    log.configure()
    paths = raw_files(raw)
    if not paths:
        typer.echo(f"no .parquet files under {raw}; run scripts/download_datasets.py first")
        raise typer.Exit(code=2)
    mod = nebius_swe_agent if name == "nebius" else open_swe_traces
    stats = mod.ingest(paths, out)
    if stats_out is not None:
        stats_out.parent.mkdir(parents=True, exist_ok=True)
        stats_out.write_text(json.dumps(stats.to_json(), indent=2) + "\n")
    typer.echo(
        f"{stats.sessions} sessions ({stats.rows_failed} rows failed), {stats.tool_calls} "
        f"tool calls, {len(stats.repos)} repos, {stats.elapsed_s:.1f} s -> {out}"
    )


@ingest_app.command("nebius")
def ingest_nebius(
    raw: Path = typer.Option(Path("data/raw/nebius"), "--raw"),
    out: Path = typer.Option(Path("data/ltf/nebius_swe_agent.ltf.jsonl"), "--out"),
    stats_out: Path | None = typer.Option(None, "--stats", help="Write ingest stats JSON."),
) -> None:
    """Ingest the downloaded nebius/SWE-agent-trajectories sample."""
    _ingest_dataset("nebius", raw, out, stats_out)


@ingest_app.command("open-swe")
def ingest_open_swe(
    raw: Path = typer.Option(Path("data/raw/open_swe"), "--raw"),
    out: Path = typer.Option(Path("data/ltf/open_swe_traces.ltf.jsonl"), "--out"),
    stats_out: Path | None = typer.Option(None, "--stats", help="Write ingest stats JSON."),
) -> None:
    """Ingest the downloaded nvidia/Open-SWE-Traces sample."""
    _ingest_dataset("open_swe", raw, out, stats_out)


@splits_app.command("make")
def splits_make(
    ltf: list[Path] = typer.Argument(..., exists=True, dir_okay=False),
    out: Path = typer.Option(Path("data/splits"), "--out"),
    seed: int = typer.Option(0, "--seed"),
) -> None:
    """Assign repos to train/validation/test (70/15/15) and save data/splits/*.json."""
    from lookahead.ingest.splits import make_splits

    summary = make_splits(list(ltf), out, seed)
    typer.echo(
        f"{summary['n_repos']} repos, {summary['n_sessions']} sessions; repos per split "
        f"{summary['repos_per_split']} -> {out}"
    )


@splits_app.command("check")
def splits_check(
    ltf: list[Path] = typer.Argument(..., exists=True, dir_okay=False),
    split_dir: Path = typer.Option(Path("data/splits"), "--splits"),
) -> None:
    """Verify zero repo overlap between splits. Exit 1 on any overlap."""
    from lookahead.ingest.splits import check_saved

    res = check_saved(split_dir, list(ltf))
    typer.echo(
        f"{'OK' if res.ok else 'FAIL'}: {len(res.overlapping_repos)} overlapping repos, "
        f"{res.unassigned_sessions} unassigned sessions"
    )
    raise typer.Exit(code=0 if res.ok else 1)


def _settings(project: bool) -> Path:
    from lookahead.ingest.claude_code_hooks import settings_path
    from lookahead.paths import claude_home

    return settings_path("project" if project else "user", Path.cwd(), claude_home())


@hooks_app.command("install")
def hooks_install(
    project: bool = typer.Option(
        False, "--project/--user", help="Project-local settings or user settings (default)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the diff, change nothing."),
) -> None:
    """Back up the settings file, then add Lookahead recording hooks."""
    from lookahead.ingest.claude_code_hooks import HooksError, install
    from lookahead.paths import lookahead_home

    path = _settings(project)
    try:
        res = install(path, lookahead_home(), dry_run=dry_run)
    except HooksError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(code=2) from e
    if not res.changed:
        typer.echo(f"already installed in {path}")
        return
    typer.echo(res.diff, nl=False)
    if dry_run:
        typer.echo("(dry run: nothing changed)")
    else:
        typer.echo(f"installed in {path}; backup at {res.backup}")
        typer.echo("undo: lookahead hooks uninstall" + (" --project" if project else ""))


@hooks_app.command("uninstall")
def hooks_uninstall(
    project: bool = typer.Option(False, "--project/--user"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    restore_backup: bool = typer.Option(
        False, "--restore-backup", help="Restore the pre-install file even if edited since."
    ),
) -> None:
    """Remove Lookahead hooks, restoring the settings file byte-for-byte."""
    from lookahead.ingest.claude_code_hooks import HooksError, uninstall
    from lookahead.paths import lookahead_home

    path = _settings(project)
    try:
        res = uninstall(path, lookahead_home(), dry_run=dry_run, restore_backup=restore_backup)
    except HooksError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(code=2) from e
    if not res.changed:
        typer.echo(f"not installed in {path}")
        return
    typer.echo(res.diff, nl=False)
    if res.warning:
        typer.echo(f"warning: {res.warning}")
    if dry_run:
        typer.echo("(dry run: nothing changed)")
    else:
        how = "restored byte-for-byte" if res.restored_exactly else "hooks removed"
        typer.echo(f"{path}: {how}")


@hooks_app.command("status")
def hooks_status(project: bool = typer.Option(False, "--project/--user")) -> None:
    """Show whether the recorder is installed and how much it has spooled."""
    from lookahead.ingest.claude_code_hooks import HooksError, status
    from lookahead.paths import lookahead_home

    path = _settings(project)
    try:
        st = status(path, lookahead_home())
    except HooksError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(code=2) from e
    typer.echo(f"settings: {path}")
    typer.echo(f"installed: {'yes' if st.installed else 'no'}")
    if st.events:
        typer.echo(f"events: {', '.join(st.events)}")
    if st.backup:
        typer.echo(f"backup: {st.backup}")
    typer.echo(f"spool: {st.spool_files} files, {st.spool_bytes} bytes")


# ------------------------------------------------------------------ profile

_SINCE_UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_since(text: str) -> float:
    """``7d`` / ``12h`` / ``30m`` / ``90s`` / ``90`` -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([dhms]?)\s*", text)
    if not m:
        raise ValueError(f"not a duration: {text!r} (use e.g. 7d, 12h, 30m)")
    return float(m[1]) * _SINCE_UNITS[m[2] or "s"]


def encode_project(path: Path) -> str:
    """Claude Code's project directory name for a working directory: every
    character outside ``[A-Za-z0-9]`` becomes ``-``."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path.expanduser().absolute()))


def _print_panel(report: Any, out_html: Path | None) -> None:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    from lookahead.ui.html_report import fmt_s

    h = report.headline
    console = Console()
    t = Table.grid(padding=(0, 2))
    t.add_column(style="bold")
    t.add_column()
    timing = ", ".join(f"{k} {v}" for k, v in report.inputs.by_timing.items()) or "none"
    t.add_row("Sessions", f"{report.inputs.sessions} (timing: {timing})")
    t.add_row("Agent time", f"{fmt_s(h.wall_s)} wall, {fmt_s(h.active_s)} active")
    t.add_row("Waiting on tools", f"{h.pct_tool_active:.1f}% of active time")
    t.add_row("Waiting on you", f"{h.pct_human:.1f}% of wall time")
    t.add_row(
        "Cache hit rate",
        f"{100 * h.cache_hit_rate:.1f}%" if h.cache_hit_rate is not None else "unknown",
    )
    if h.spend_usd is not None:
        inr = f" (INR {h.spend_inr:,.0f})" if h.spend_inr is not None else ""
        extra = f"; {h.unpriced_calls} calls unpriced" if h.unpriced_calls else ""
        t.add_row("Spend", f"${h.spend_usd:,.2f} at list prices{inr}{extra}")
    else:
        t.add_row("Spend", "unknown (no priced model calls)")
    if report.cache is not None and report.cache.breaks:
        t.add_row(
            "Cache breaks",
            f"{report.cache.breaks}, {report.cache.missing_tokens:,} tokens re-written "
            f"(~${report.cache.usd_lost:,.2f})",
        )
    t.add_row(
        "Amdahl ceiling",
        f"{h.amdahl.s_max:.2f}x  (even perfect speculation caps your speedup here)",
    )
    for i, o in enumerate(report.opportunities[:3], 1):
        t.add_row(f"Opportunity {i}", f"{o.title} (~{fmt_s(o.seconds)})")
    for w in report.warnings:
        t.add_row("Warning", w)
    console.print(Panel(t, title="Lookahead profile", expand=False))
    if out_html is not None:
        console.print(f"Report: {out_html}")
    console.print(f"Next: {report.next_step}")


def _load_sessions(
    ltf: list[Path] | None,
    projects_dir: Path | None,
    project: Path | None,
    spool_dir: Path | None,
    since_s: float | None,
) -> tuple[list[Any], str]:
    """Sessions from LTF files, or from Claude Code logs merged with the spool."""
    import time

    from lookahead.paths import claude_home
    from lookahead.paths import spool_dir as default_spool

    sessions: list[Any] = []
    if ltf:
        from lookahead.ltf.io import read_sessions

        for f in ltf:
            sessions.extend(read_sessions(f))
        return sessions, "ltf"
    from lookahead.ingest.claude_code_hooks import merge_spool, read_spool
    from lookahead.ingest.claude_code_logs import ingest_dir

    root = projects_dir or claude_home() / "projects"
    proj = encode_project(project) if project is not None else None
    cutoff = time.time() - since_s if since_s is not None else None
    spool = spool_dir or default_spool()
    for r in ingest_dir(root, cutoff, proj):
        s = r.session
        if spool.is_dir():
            s = merge_spool(s, read_spool(spool, str(s.meta.get("source_session_id", ""))))
        sessions.append(s)
    return sessions, "claude_code_project" if proj else "claude_code"


@app.command()
def profile(
    since: str | None = typer.Option(None, "--since", help="Only sessions changed in e.g. 7d."),
    project: Path | None = typer.Option(None, "--project", help="Only this project's sessions."),
    projects_dir: Path | None = typer.Option(
        None, "--projects-dir", help="Default: ~/.claude/projects."
    ),
    spool_dir: Path | None = typer.Option(None, "--spool-dir", help="Default: ~/.lookahead/spool."),
    ltf: list[Path] | None = typer.Option(
        None, "--ltf", exists=True, dir_okay=False, help="Profile LTF files instead of logs."
    ),
    out: Path | None = typer.Option(None, "--out", help="Output dir. Default: ~/.lookahead."),
    as_json: bool = typer.Option(False, "--json", help="Print the report as JSON."),
    verbose: bool = typer.Option(False, "--verbose", help="Show ingest log messages."),
    inr_per_usd: float | None = typer.Option(
        None, "--inr-per-usd", help="Also show spend in INR at this rate (you supply it)."
    ),
) -> None:
    """Profile Claude Code sessions (read-only): print a summary, write report.html."""
    import logging

    from lookahead import log
    from lookahead.cachelens.pricing import load_pricing
    from lookahead.paths import lookahead_home
    from lookahead.profile.report import build_report
    from lookahead.ui.html_report import write_report

    log.configure(level=logging.INFO if verbose else logging.ERROR, force=True)
    try:
        since_s = parse_since(since) if since else None
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--since") from e
    sessions, source = _load_sessions(ltf, projects_dir, project, spool_dir, since_s)
    report = build_report(sessions, source=source, pricing=load_pricing(), inr_per_usd=inr_per_usd)
    out_dir = out or lookahead_home()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "profile.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    html = write_report(report, out_dir / "report.html")
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        _print_panel(report, html)


@app.command()
def report(
    from_: Path | None = typer.Option(
        None, "--from", help="profile.json to render. Default: ~/.lookahead/profile.json."
    ),
    out: Path | None = typer.Option(None, "--out", help="Default: report.html next to it."),
    open_: bool = typer.Option(False, "--open", help="Open the report in a browser."),
    share: bool = typer.Option(False, "--share", help="Print an anonymised text summary."),
) -> None:
    """Regenerate the HTML report from the last `lookahead profile` run."""
    from lookahead.paths import lookahead_home
    from lookahead.profile.report import ProfileReport, share_text
    from lookahead.ui.html_report import write_report

    src = from_ or lookahead_home() / "profile.json"
    if not src.is_file():
        typer.echo(f"no profile at {src}; run `lookahead profile` first", err=True)
        raise typer.Exit(code=2)
    rep = ProfileReport.model_validate_json(src.read_text(encoding="utf-8"))
    if share:
        typer.echo(share_text(rep))
        return
    html = write_report(rep, out or src.with_name("report.html"))
    typer.echo(f"Report: {html}")
    if open_:  # pragma: no cover - opens a browser
        import webbrowser

        webbrowser.open(html.resolve().as_uri())


cache_app = typer.Typer(no_args_is_help=True, help="Prompt-cache analysis.")
app.add_typer(cache_app, name="cache")


@cache_app.command("audit")
def cache_audit(
    since: str | None = typer.Option(None, "--since", help="Only sessions changed in e.g. 7d."),
    project: Path | None = typer.Option(None, "--project"),
    projects_dir: Path | None = typer.Option(None, "--projects-dir"),
    ltf: list[Path] | None = typer.Option(None, "--ltf", exists=True, dir_okay=False),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Prompt-cache findings with tokens and money lost, and a fix for each (read-only)."""
    import json
    import logging

    from lookahead import log
    from lookahead.cachelens.pricing import load_pricing
    from lookahead.profile.report import cache_summary

    log.configure(level=logging.ERROR, force=True)
    try:
        since_s = parse_since(since) if since else None
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--since") from e
    sessions, _ = _load_sessions(ltf, projects_dir, project, None, since_s)
    pricing = load_pricing()
    summary = cache_summary(sessions, pricing)
    if as_json:
        typer.echo(json.dumps({"pricing_version": pricing.label, **summary.model_dump()}, indent=2))
        return
    hr = f"{100 * summary.hit_rate:.1f}%" if summary.hit_rate is not None else "unknown"
    typer.echo(
        f"{len(sessions)} sessions, {summary.calls} model calls, cache hit rate {hr}, "
        f"{summary.breaks} breaks, {summary.missing_tokens:,} tokens re-written "
        f"(~${summary.usd_lost:,.2f} at pricing {pricing.label})"
    )
    for k in summary.by_kind:
        typer.echo(
            f"- {k.kind}: {k.breaks} breaks, {k.missing_tokens:,} tokens, ${k.usd_lost:,.2f}. "
            f"Fix: {k.fix}"
        )


effects_app = typer.Typer(no_args_is_help=True, help="Tool effect classes (read-only).")
app.add_typer(effects_app, name="effects")


@effects_app.command("shell")
def effects_shell(command: str = typer.Argument(..., help="A shell command string.")) -> None:
    """Classify a shell command (E0, E1 or UNKNOWN) and say why. Runs nothing."""
    from lookahead.effects.shell import classify_shell

    v = classify_shell(command)
    typer.echo(f"{v.effect.value}: {v.reason}")


def doctor_report(project: Path | None, global_config: Path | None) -> dict[str, Any]:
    """Environment checks, effective config and every registry classification."""
    import platform
    import shutil
    import sys
    from collections import Counter

    from lookahead.effects.classify import Classifier
    from lookahead.effects.config import load_config

    cfg = load_config(global_config, project)
    c = Classifier(cfg)
    tools = []
    for e in c.registry.entries():
        eff = "shell" if e.shell else (e.effect.value if e.effect else "")
        o = cfg.overrides.get(f"{e.group.removesuffix('-legacy')}:{e.tool}")
        tools.append(
            {"group": e.group, "tool": e.tool, "effect": eff,
             "override": o.value if o else None, "source": e.source}
        )  # fmt: skip
    return {
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.machine()}",
        "binaries": {b: shutil.which(b) for b in ("git", "rg", "bash", "zsh")},
        "config_files": list(cfg.sources),
        "mode": cfg.mode.value,
        "allow_hosts": sorted(cfg.allow_hosts),
        "trust_annotations": sorted(cfg.trust_annotations),
        "servers": dict(cfg.servers),
        "overrides": {k: v.value for k, v in sorted(cfg.overrides.items())},
        "budgets": {
            "max_concurrent": cfg.budgets.max_concurrent,
            "cpu_seconds_per_minute": cfg.budgets.cpu_seconds_per_minute,
            "sandbox_disk_bytes": cfg.budgets.sandbox_disk_bytes,
        },
        "registry_checked": c.registry.checked,
        "registry_counts": dict(sorted(Counter(t["effect"] for t in tools).items())),
        "tools": tools,
    }


@app.command()
def doctor(
    project: Path | None = typer.Option(None, "--project", help="Project with .lookahead.toml."),
    config: Path | None = typer.Option(None, "--config", help="Global config file."),
    tools: bool = typer.Option(False, "--tools", help="List every registry tool."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Check the environment and show config, overrides and tool classes. Changes nothing."""
    import json

    r = doctor_report(project, config)
    if as_json:
        typer.echo(json.dumps(r, indent=2))
        return
    typer.echo(f"Python {r['python']} on {r['platform']}")
    for b, where in r["binaries"].items():
        typer.echo(f"  {b}: {where or 'not found'}")
    typer.echo(f"Config: {', '.join(r['config_files']) or 'none (defaults)'}")
    typer.echo(f"Mode: {r['mode']}")
    typer.echo(f"Allowlisted hosts (E2): {', '.join(r['allow_hosts']) or 'none'}")
    typer.echo(f"Trusted MCP annotations: {', '.join(r['trust_annotations']) or 'none'}")
    for name, pkg in r["servers"].items():
        typer.echo(f"  server {name} = {pkg}")
    if r["overrides"]:
        typer.echo("User overrides (these may loosen a class):")
        for k, v in r["overrides"].items():
            typer.echo(f"  {k} -> {v}")
    else:
        typer.echo("User overrides: none")
    b = r["budgets"]
    typer.echo(
        f"Budgets: {b['max_concurrent']} concurrent, {b['cpu_seconds_per_minute']:g} CPU-s/min, "
        f"{b['sandbox_disk_bytes'] / 1024**3:g} GB sandbox"
    )
    counts = ", ".join(f"{k} {v}" for k, v in r["registry_counts"].items())
    typer.echo(f"Registry (checked {r['registry_checked']}): {counts}; anything else is UNKNOWN")
    if tools:
        for t in r["tools"]:
            extra = f" (override {t['override']})" if t["override"] else ""
            typer.echo(f"  {t['group']}:{t['tool']}  {t['effect']}{extra}")


gateway_app = typer.Typer(no_args_is_help=True, help="Speculative MCP gateway (PRD 10).")
app.add_typer(gateway_app, name="gateway")


@gateway_app.command("run")
def gateway_run(
    project: Path = typer.Option(..., "--project", help="Repository the agent works in."),
    bundle: Path | None = typer.Option(None, "--bundle", help="Predictor bundle directory."),
    test_command: str = typer.Option("pytest -q", "--test-command"),
    no_builtin: bool = typer.Option(False, "--no-builtin", help="Only proxy upstream tools."),
) -> None:
    """Run the gateway as a stdio MCP server (the agent launches this)."""
    import logging

    from lookahead import log
    from lookahead.gateway.server import GatewayOptions, run

    log.configure(level=logging.ERROR, force=True)  # stdout is the MCP channel
    run(GatewayOptions(project=project, bundle=bundle, test_command=test_command,
                       builtin=not no_builtin, client="claude-code"))  # fmt: skip


@gateway_app.command("wrap")
def gateway_wrap(
    project: Path = typer.Option(Path("."), "--project"),
    agent: str = typer.Option("claude-code", "--agent"),
    bundle: Path | None = typer.Option(None, "--bundle"),
    test_command: str | None = typer.Option(
        None,
        "--test-command",
        help="Command for run_tests (use absolute paths: agents may "
        "launch the gateway without your shell's PATH).",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the change; write nothing."),
) -> None:
    """Route a project's stdio MCP servers through Lookahead (reversible)."""
    from lookahead.gateway.wrap import WrapError, apply_wrap, plan_wrap

    try:
        plan = plan_wrap(project, bundle, agent, test_command)
    except WrapError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(plan.diff() or "(no change)")
    typer.echo(
        f"Moves {len(plan.moved)} stdio server(s) to Lookahead: "
        f"{', '.join(sorted(plan.moved)) or 'none'}"
    )
    if plan.kept:
        typer.echo(
            f"Leaves {len(plan.kept)} non-stdio server(s) as they are: {', '.join(plan.kept)}"
        )
    if plan.moved:
        typer.echo(
            "Tool names change: mcp__<server>__<tool> becomes mcp__lookahead__<server>__<tool>; "
            "permission rules naming the old tools will not match."
        )
    typer.echo("Claude Code will ask once to approve the new 'lookahead' project server.")
    if dry_run:
        typer.echo("(dry run: nothing written)")
        return
    apply_wrap(plan)
    typer.echo(f"Wrapped {plan.path}. Undo with: lookahead gateway unwrap --project {plan.project}")


@gateway_app.command("unwrap")
def gateway_unwrap(
    project: Path = typer.Option(Path("."), "--project"),
    force: bool = typer.Option(False, "--force"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Restore the project's MCP config byte-for-byte."""
    from lookahead.gateway.wrap import WrapError, unwrap

    try:
        typer.echo(unwrap(project, force=force, dry_run=dry_run))
    except WrapError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e


@gateway_app.command("status")
def gateway_status(project: Path = typer.Option(Path("."), "--project")) -> None:
    """Is the project wrapped, and is its config unchanged since?"""
    import json

    from lookahead.gateway.wrap import status

    typer.echo(json.dumps(status(project), indent=2))


@app.command()
def mode(
    value: str = typer.Argument(..., help="off | shadow | on"),
    force: bool = typer.Option(False, "--force", help="Allow `on` despite shadow mismatches."),
    config: Path | None = typer.Option(None, "--config", help="Config file to change."),
) -> None:
    """Set the speculation mode in ~/.lookahead/config.toml (PRD 7.5)."""
    from lookahead.gateway.config import home
    from lookahead.gateway.modes import ModeError, set_mode

    try:
        typer.echo(set_mode(value, config or home() / "config.toml", home() / "sessions", force))
    except ModeError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e


@app.command()
def top(
    once: bool = typer.Option(False, "--once", help="Print one snapshot and exit."),
    sessions: Path | None = typer.Option(None, "--sessions"),
    interval: float = typer.Option(1.0, "--interval"),
) -> None:
    """Live view of the current gateway session (read-only)."""
    import time as _time

    from rich.console import Console
    from rich.live import Live

    from lookahead.gateway.config import home
    from lookahead.ui.top import load, render

    d = sessions or home() / "sessions"
    data = load(d)
    if data is None:
        typer.echo(f"no gateway session in {d}")
        raise typer.Exit(1)
    if once:
        Console().print(render(data))
        return
    with Live(render(data), refresh_per_second=4) as live:
        try:
            while True:
                _time.sleep(interval)
                data = load(d) or data
                live.update(render(data))
        except KeyboardInterrupt:
            return


def main() -> None:
    app()


if __name__ == "__main__":
    main()
