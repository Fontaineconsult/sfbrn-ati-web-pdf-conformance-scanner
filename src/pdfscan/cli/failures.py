"""`pdfscan failures [site]` -- diagnostic report of crawl/verify failures.

Surfaces the ``failure`` rows recorded during crawling and verification, grouped
for quick triage. Crawl-level rows like ``crawl <url>: HTTP 403`` reveal when a
host (e.g. behind Cloudflare or Pantheon) refused the scanner outright -- the
evidence to hand to the site's web/hosting team.
"""

from __future__ import annotations

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService

# Colour per failure kind so the report scans at a glance.
_KIND_STYLE = {
    "crawl": "red",
    "download": "red",
    "verapdf": "yellow",
    "resolve": "yellow",
    "save": "yellow",
    "content": "magenta",
    "encrypted": "magenta",
    "other": "dim",
}


def _settings(ctx: typer.Context) -> Settings:
    return ctx.obj


def _status_style(code: int | None) -> str:
    if code is None:
        return "dim"
    if 400 <= code < 500:
        return "red"
    if code >= 500:
        return "yellow"
    return "green"


def failures(
    ctx: typer.Context,
    name: str = typer.Argument(
        None, help="Site to diagnose (omit and use --all for every site in the session)."
    ),
    all_sites: bool = typer.Option(
        False, "--all", "-a", help="Report failures across all sites in this session."
    ),
    kind: str = typer.Option(
        None, "--kind", "-k", help="Only show this kind (crawl/download/verapdf/resolve/save/...)."
    ),
    limit: int = typer.Option(
        50, "--limit", "-n", help="Max detail rows to show (0 = all)."
    ),
) -> None:
    """Print a diagnostic report of recorded failures for a site (or --all).

    Shows a summary by kind and HTTP status, then a per-failure detail table. Use
    this when a scan finds fewer (or zero) PDFs than expected -- a row such as
    ``crawl https://host/: HTTP 403`` is direct evidence the server blocked the
    crawler rather than the page lacking PDFs.
    """
    from rich.console import Console
    from rich.table import Table

    settings = _settings(ctx)
    if not all_sites and not name:
        typer.echo("Provide a site name, or use --all for every site in the session.")
        raise typer.Exit(code=1)

    svc = ScannerService(settings)
    try:
        data = svc.failures(None if all_sites else name)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc

    console = Console()
    scope = "all sites" if all_sites else f"'{name}'"

    if data["total"] == 0:
        console.print(f"[green]No failures recorded for {scope}.[/]")
        return

    # -- summary ----------------------------------------------------------------
    console.print(f"[bold]Failure diagnostics for {scope}[/]  ({data['total']} total)")
    by_kind = ", ".join(
        f"[{_KIND_STYLE.get(k, '')}]{k}[/]={v}" for k, v in sorted(data["by_kind"].items())
    )
    console.print(f"  by kind   : {by_kind}")
    if data["by_status"]:
        by_status = ", ".join(
            f"[{_status_style(int(c))}]HTTP {c}[/]={v}" for c, v in data["by_status"].items()
        )
        console.print(f"  by status : {by_status}")
    if all_sites and len(data["by_site"]) > 1:
        by_site = ", ".join(f"{s}={v}" for s, v in sorted(data["by_site"].items()))
        console.print(f"  by site   : {by_site}")

    # -- detail table -----------------------------------------------------------
    rows = data["failures"]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
        if not rows:
            console.print(f"\n[dim]No failures of kind '{kind}'.[/]")
            return

    shown = rows if limit <= 0 else rows[:limit]
    table = Table(show_header=True, header_style="bold", expand=False)
    table.add_column("#", justify="right", style="dim")
    if all_sites:
        table.add_column("Site")
    table.add_column("Kind")
    table.add_column("HTTP", justify="right")
    table.add_column("Message", overflow="fold", max_width=92)

    for i, r in enumerate(shown, 1):
        status = r["http_status"]
        status_cell = f"[{_status_style(status)}]{status}[/]" if status else "[dim]-[/]"
        cells = [str(i)]
        if all_sites:
            cells.append(r["site"])
        cells += [
            f"[{_KIND_STYLE.get(r['kind'], '')}]{r['kind']}[/]",
            status_cell,
            r["detail"],
        ]
        table.add_row(*cells)

    console.print(table)
    if len(shown) < len(rows):
        console.print(
            f"[dim]... {len(rows) - len(shown)} more; raise --limit or filter --kind.[/]"
        )
