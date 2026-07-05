"""`pdfscan doc ...` - lifecycle work items: list, show, set, advance, sync, log, board."""

from __future__ import annotations

import json

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService

doc_app = typer.Typer(help="Remediation lifecycle documents (one per unique PDF).")


def _svc(ctx: typer.Context) -> ScannerService:
    settings: Settings = ctx.obj
    return ScannerService(settings)


def _fail(exc: ScannerError) -> typer.Exit:
    typer.echo(str(exc))
    return typer.Exit(code=1)


def _short(url: str, width: int = 70) -> str:
    return url if len(url) <= width else url[: width - 1] + "…"


@doc_app.command("sync")
def doc_sync(ctx: typer.Context, site: str = typer.Argument(..., help="Site name.")) -> None:
    """Create/refresh lifecycle documents for a site from scan evidence."""
    try:
        counts = _svc(ctx).sync_documents(site)
    except ScannerError as exc:
        raise _fail(exc) from exc
    typer.echo(
        f"Synced: created={counts['created']} verified={counts['verified']} "
        f"compliant={counts['compliant']} demoted={counts['demoted']}"
    )


@doc_app.command("list")
def doc_list(
    ctx: typer.Context,
    site: str = typer.Argument(None, help="Site name (omit for all sites)."),
    status: str = typer.Option(None, "--status", help="Filter by lifecycle status."),
    assignee: str = typer.Option(None, "--assignee", help="Filter by assignee email."),
    triage: bool = typer.Option(False, "--needs-triage", help="Only untriaged documents."),
    limit: int = typer.Option(30, "--limit", "-n", help="Max rows (0 = all)."),
) -> None:
    """List documents, highest priority first."""
    try:
        docs = _svc(ctx).list_documents(
            site, status=status, assignee=assignee, needs_triage=triage
        )
    except ScannerError as exc:
        raise _fail(exc) from exc
    if not docs:
        typer.echo("No documents. Run a crawl/verify or `pdfscan doc sync <site>` first.")
        return
    shown = docs if limit == 0 else docs[:limit]
    typer.echo(f"{'id':>5}  {'prio':>7}  {'status':<18} {'disposition':<18} {'refs':>4}  url")
    for d in shown:
        typer.echo(
            f"{d['id']:>5}  {d['priority']:>7.1f}  {d['status']:<18} "
            f"{d['disposition'] or '-':<18} {d['references']:>4}  {_short(d['pdf_url'])}"
        )
    if len(docs) > len(shown):
        typer.echo(f"... {len(docs) - len(shown)} more (raise --limit)")


@doc_app.command("show")
def doc_show(ctx: typer.Context, doc_id: int) -> None:
    """Full card for one document: fields, scan signals, audit history."""
    try:
        card = _svc(ctx).show_document(doc_id)
    except ScannerError as exc:
        raise _fail(exc) from exc
    events = card.pop("events")
    typer.echo(json.dumps(card, indent=2, default=str))
    typer.echo("history:")
    for e in events:
        detail = e.get("detail") or {}
        typer.echo(f"  {e['created_at']}  {e['actor']:<16} {e['action']:<14} {detail}")


@doc_app.command("set")
def doc_set(
    ctx: typer.Context,
    doc_id: int,
    assignee: str = typer.Option(None, "--assignee", help="Assignee (person email)."),
    due: str = typer.Option(None, "--due", help="Due date (YYYY-MM-DD)."),
    tier: str = typer.Option(None, "--tier", help="Effort tier: bronze|silver|gold."),
    route: str = typer.Option(None, "--route", help="in_house | vendor | owner."),
    critical: bool = typer.Option(
        None, "--critical/--not-critical", help="Critical-service document flag."
    ),
    audience: str = typer.Option(None, "--audience", help="public | internal."),
    playbook: str = typer.Option(None, "--playbook", help="Override the playbook."),
) -> None:
    """Update workflow metadata on a document."""
    fields = {
        k: v
        for k, v in {
            "assignee_email": assignee,
            "due_date": due,
            "effort_tier": tier,
            "route": route,
            "critical_flag": critical,
            "audience": audience,
            "playbook": playbook,
        }.items()
        if v is not None
    }
    if not fields:
        typer.echo("Nothing to set. See --help for available fields.")
        raise typer.Exit(code=1)
    try:
        result = _svc(ctx).set_document(doc_id, **fields)
    except ScannerError as exc:
        raise _fail(exc) from exc
    typer.echo(f"Updated #{doc_id}: {result['updated']}")
    if result.get("warning"):
        typer.echo(f"Warning: {result['warning']}")


@doc_app.command("advance")
def doc_advance(
    ctx: typer.Context,
    doc_id: int,
    to: str = typer.Argument(..., help="Target lifecycle status."),
    reason: str = typer.Option(None, "--reason", help="Why (recorded in the audit log)."),
) -> None:
    """Move a document along its lifecycle branch (scanner-only states refused)."""
    try:
        result = _svc(ctx).advance_document(doc_id, to, reason=reason)
    except ScannerError as exc:
        raise _fail(exc) from exc
    typer.echo(f"#{doc_id} -> {result['status']}")


@doc_app.command("board")
def doc_board(
    ctx: typer.Context,
    site: str = typer.Argument(None, help="Site name (omit for all sites)."),
) -> None:
    """Status-column counts: the project-management overview."""
    try:
        board = _svc(ctx).document_board(site)
    except ScannerError as exc:
        raise _fail(exc) from exc
    if not board["columns"]:
        typer.echo("No documents yet.")
        return
    for status, n in sorted(board["columns"].items(), key=lambda kv: -kv[1]):
        typer.echo(f"{status:<22} {n:>5}")
    typer.echo(f"{'total':<22} {board['total']:>5}")
