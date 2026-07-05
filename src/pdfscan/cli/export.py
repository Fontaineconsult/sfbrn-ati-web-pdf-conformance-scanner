"""`pdfscan export csv|json|excel <site> --out PATH`."""

from __future__ import annotations

from pathlib import Path

import typer

from pdfscan.config import Settings
from pdfscan.exporters import collect_rows, export_csv, export_excel, export_html, export_json

export_app = typer.Typer(help="Export results (csv/json/excel/html).", no_args_is_help=True)

_WRITERS = {"csv": export_csv, "json": export_json, "excel": export_excel, "html": export_html}


def _settings(ctx: typer.Context) -> Settings:
    return ctx.obj


def _export(
    ctx: typer.Context,
    fmt: str,
    site: str | None,
    out: Path,
    all_sites: bool,
    with_files: bool = False,
    references: bool = False,
) -> None:
    settings = _settings(ctx)
    if not site and not all_sites:
        typer.echo("Specify a site name or --all.")
        raise typer.Exit(code=1)
    try:
        # Default: one row per unique PDF (with a `references` count). --references
        # expands to one row per (PDF, linking page) -- the raw link graph.
        rows = collect_rows(settings, None if all_sites else site, collapse=not references)
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    if fmt == "html":
        path = export_html(rows, out, with_files=with_files)
    else:
        path = _WRITERS[fmt](rows, out)
    unit = "reference" if references else "unique-PDF"
    typer.echo(f"Wrote {len(rows)} {unit} rows to {path}")


_REFERENCES_OPT = typer.Option(
    False,
    "--references/--unique",
    help="One row per (PDF, linking page) instead of per unique PDF (default: unique).",
)


@export_app.command("csv")
def export_csv_cmd(
    ctx: typer.Context,
    site: str | None = typer.Argument(None),
    out: Path = typer.Option(..., "--out", "-o"),
    all_sites: bool = typer.Option(False, "--all"),
    references: bool = _REFERENCES_OPT,
) -> None:
    _export(ctx, "csv", site, out, all_sites, references=references)


@export_app.command("json")
def export_json_cmd(
    ctx: typer.Context,
    site: str | None = typer.Argument(None),
    out: Path = typer.Option(..., "--out", "-o"),
    all_sites: bool = typer.Option(False, "--all"),
    references: bool = _REFERENCES_OPT,
) -> None:
    _export(ctx, "json", site, out, all_sites, references=references)


@export_app.command("excel")
def export_excel_cmd(
    ctx: typer.Context,
    site: str | None = typer.Argument(None),
    out: Path = typer.Option(..., "--out", "-o"),
    all_sites: bool = typer.Option(False, "--all"),
    references: bool = _REFERENCES_OPT,
) -> None:
    _export(ctx, "excel", site, out, all_sites, references=references)


@export_app.command("html")
def export_html_cmd(
    ctx: typer.Context,
    site: str | None = typer.Argument(None),
    out: Path = typer.Option(..., "--out", "-o"),
    all_sites: bool = typer.Option(False, "--all"),
    with_files: bool = typer.Option(
        False,
        "--with-files/--no-files",
        help="Copy needs-remediation PDFs into a folder beside the report and link them.",
    ),
    references: bool = _REFERENCES_OPT,
) -> None:
    """Write a status-demarcated HTML accessibility report."""
    _export(ctx, "html", site, out, all_sites, with_files=with_files, references=references)
