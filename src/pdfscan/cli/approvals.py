"""`pdfscan approvals ...` - review and resolve actions staged by an AI agent.

Agents driving pdfscan over MCP can draft everything but cannot send outreach
or apply bulk changes; those land here as pending approvals. Approving executes
the action under YOUR identity; the agent's request stays on the audit trail.
"""

from __future__ import annotations

import json

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService

approvals_app = typer.Typer(help="Human gate for agent-staged actions.")


def _svc(ctx: typer.Context) -> ScannerService:
    settings: Settings = ctx.obj
    return ScannerService(settings)


@approvals_app.command("list")
def approvals_list(
    ctx: typer.Context,
    status: str = typer.Option(
        "pending", "--status", help="pending | approved | rejected | all."
    ),
) -> None:
    """List staged agent actions (default: the ones awaiting you)."""
    rows = _svc(ctx).list_approvals(None if status == "all" else status)
    if not rows:
        typer.echo("No approvals" + (f" with status '{status}'." if status != "all" else "."))
        return
    for r in rows:
        typer.echo(
            f"#{r['id']}  [{r['status']}] {r['action_type']}  "
            f"requested_by={r['requested_by']}  {r['created_at']}"
        )
        typer.echo(f"    payload: {json.dumps(r['payload'])}")
        if r["resolved_by"]:
            typer.echo(f"    resolved by {r['resolved_by']} at {r['resolved_at']}"
                       + (f": {r['resolution_note']}" if r["resolution_note"] else ""))


@approvals_app.command("approve")
def approvals_approve(
    ctx: typer.Context,
    approval_id: int,
    note: str = typer.Option(None, "--note", help="Optional note for the audit log."),
) -> None:
    """Approve and EXECUTE a staged action under your identity."""
    try:
        res = _svc(ctx).resolve_approval(approval_id, approve=True, note=note)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    typer.echo(f"Approved #{approval_id}; executed: {json.dumps(res.get('executed'))}")


@approvals_app.command("reject")
def approvals_reject(
    ctx: typer.Context,
    approval_id: int,
    reason: str = typer.Option(..., "--reason", help="Why (recorded for the agent)."),
) -> None:
    """Reject a staged action (nothing executes)."""
    try:
        _svc(ctx).resolve_approval(approval_id, approve=False, note=reason)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    typer.echo(f"Rejected #{approval_id}: {reason}")
