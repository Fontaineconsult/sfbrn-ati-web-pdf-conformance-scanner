"""`pdfscan serve` - the web UI for project managers, remediators, and QA."""

from __future__ import annotations

import typer

from pdfscan.config import Settings


def serve(
    ctx: typer.Context,
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address (0.0.0.0 for LAN)."),
    port: int = typer.Option(8787, "--port", help="Port."),
) -> None:
    """Serve the browser UI (board, work queue, QA, outreach, approvals)."""
    settings: Settings = ctx.obj
    try:
        import uvicorn

        from pdfscan.web import create_app
    except ImportError as exc:
        typer.echo(
            "The web UI needs the optional web dependencies:\n"
            '  pip install -e ".[web]"'
        )
        raise typer.Exit(code=1) from exc

    admins = settings.get("web.admins") or []
    if not admins:
        typer.echo(
            "Note: web.admins is empty in settings.yaml -- everyone gets worker/QA "
            "access only; add architect emails to enable triage/outreach/approvals."
        )
    typer.echo(f"pdfscan web UI on http://{host}:{port}  (Ctrl-C to stop)")
    uvicorn.run(create_app(settings), host=host, port=port, log_level="warning")
