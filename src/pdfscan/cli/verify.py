"""`pdfscan verify <site>` - download discovered PDFs and run veraPDF + analysis."""

from __future__ import annotations

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService


def _settings(ctx: typer.Context) -> Settings:
    return ctx.obj


def verify(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Configured site name."),
    refresh: bool = typer.Option(False, "--refresh", help="Re-verify already-reported PDFs too."),
    limit: int | None = typer.Option(None, "--limit", help="Only verify the first N PDFs."),
    save: bool = typer.Option(True, "--save/--no-save", help="Save copies for remediation."),
) -> None:
    """Verify a site's PDFs for accessibility."""
    svc = ScannerService(_settings(ctx))

    def _progress(done: int, total: int, counts: dict[str, int]) -> None:
        typer.echo(
            f"  {done}/{total} (verified={counts['verified']} "
            f"reused={counts['reused']} failed={counts['failed']})"
        )

    try:
        counts = svc.verify(name, limit=limit, save=save, refresh=refresh, progress=_progress)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"Done: verified={counts['verified']} reused={counts['reused']} failed={counts['failed']}"
    )
