"""``lookahead`` command-line interface (Typer)."""

from __future__ import annotations

from pathlib import Path

import typer

from lookahead import __version__

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Lookahead for coding agents.")
ltf_app = typer.Typer(no_args_is_help=True, help="Lookahead Trace Format tools.")
app.add_typer(ltf_app, name="ltf")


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


def main() -> None:
    app()
