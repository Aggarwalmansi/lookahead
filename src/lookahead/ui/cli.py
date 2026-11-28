"""``lookahead`` command-line interface (Typer)."""

from __future__ import annotations

from pathlib import Path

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


def main() -> None:
    app()
