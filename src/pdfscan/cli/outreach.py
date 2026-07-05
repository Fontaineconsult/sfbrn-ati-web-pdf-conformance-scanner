"""`pdfscan outreach ...` - owner-chasing CRM (log-only; the human sends email).

`draft` renders a template into a thread, `send` marks it sent and starts the
follow-up clock, `log` records responses, `due` is the daily chase list, and
`escalate` re-addresses a silent thread to a manager. `pdfscan vendor bundle`
packages vendor-routed documents for hand-off.
"""

from __future__ import annotations

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService

outreach_app = typer.Typer(help="Owner outreach: draft, send (log-only), chase, escalate.")
vendor_app = typer.Typer(help="Vendor hand-off for vendor-routed documents.")


def _svc(ctx: typer.Context) -> ScannerService:
    settings: Settings = ctx.obj
    return ScannerService(settings)


def _fail(exc: ScannerError) -> typer.Exit:
    typer.echo(str(exc))
    return typer.Exit(code=1)


def _print_draft(res: dict) -> None:
    typer.echo(f"thread #{res['thread_id']}  message #{res['message_id']}")
    typer.echo(f"to: {res['recipient']}"
               + (f" <{res['recipient_email']}>" if res.get("recipient_email") else ""))
    typer.echo(f"subject: {res['subject']}\n")
    typer.echo(res["body"])
    typer.echo(f"\nSend it from your mail client, then: pdfscan outreach send {res['message_id']}")


@outreach_app.command("draft")
def outreach_draft(
    ctx: typer.Context,
    template: str = typer.Argument(
        ..., help="Template: replace_request | reminder | escalation | removal_confirm."
    ),
    owner: str = typer.Option(None, "--owner", help="Owner org key."),
    person: str = typer.Option(None, "--person", help="Recipient email (overrides --owner)."),
    site: str = typer.Option(None, "--site", help="Site for merge fields / owner fallback."),
    docs: str = typer.Option(None, "--docs", help="Comma-separated document ids to attach."),
) -> None:
    """Render a draft message into a new thread (nothing is sent)."""
    doc_ids = [int(x) for x in docs.split(",") if x.strip()] if docs else None
    try:
        res = _svc(ctx).outreach_draft(
            template, owner=owner, person=person, site=site, doc_ids=doc_ids
        )
    except ScannerError as exc:
        raise _fail(exc) from exc
    _print_draft(res)


@outreach_app.command("send")
def outreach_send(ctx: typer.Context, message_id: int) -> None:
    """Mark a draft as sent (after you emailed it) and start the follow-up clock."""
    try:
        res = _svc(ctx).outreach_send(message_id)
    except ScannerError as exc:
        raise _fail(exc) from exc
    typer.echo(f"Message #{message_id} logged as sent; follow up by {res['respond_by']}.")


@outreach_app.command("log")
def outreach_log(
    ctx: typer.Context,
    thread_id: int,
    note: str = typer.Argument(..., help="What the owner said (reply, call, hallway)."),
    next_days: int = typer.Option(
        None, "--next", help="Check back in N days (sets next_action_at)."
    ),
    close: bool = typer.Option(False, "--close", help="Resolve and close the thread."),
) -> None:
    """Record an inbound response on a thread."""
    try:
        res = _svc(ctx).outreach_log(thread_id, note, next_days=next_days, close=close)
    except ScannerError as exc:
        raise _fail(exc) from exc
    nxt = f"; next action {res['next_action_at']}" if res["next_action_at"] else ""
    typer.echo(f"Thread #{thread_id} -> {res['status']}{nxt}")


@outreach_app.command("due")
def outreach_due(ctx: typer.Context) -> None:
    """Today's chase list: open threads whose follow-up date has arrived."""
    rows = _svc(ctx).outreach_due()
    if not rows:
        typer.echo("Nothing due. Inbox zero.")
        return
    typer.echo(f"{'id':>4}  {'due':<12} {'lvl':>3}  {'status':<10} {'who':<28} subject")
    for t in rows:
        who = t["person"] or t["owner"] or "?"
        typer.echo(
            f"{t['id']:>4}  {t['next_action_at'] or '-':<12} {t['escalation_level']:>3}  "
            f"{t['status']:<10} {who:<28} {t['subject'][:60]}"
        )


@outreach_app.command("list")
def outreach_list(
    ctx: typer.Context,
    site: str = typer.Option(None, "--site"),
    status: str = typer.Option(None, "--status", help="open | responded | escalated | closed."),
) -> None:
    """All threads (optionally filtered)."""
    try:
        rows = _svc(ctx).outreach_list(site=site, status=status)
    except ScannerError as exc:
        raise _fail(exc) from exc
    if not rows:
        typer.echo("No threads.")
        return
    for t in rows:
        who = t["person"] or t["owner"] or "?"
        typer.echo(
            f"#{t['id']}  [{t['status']}] {who} -- {t['subject'][:70]} "
            f"(docs={t['doc_count']} msgs={t['message_count']} next={t['next_action_at'] or '-'})"
        )


@outreach_app.command("show")
def outreach_show(ctx: typer.Context, thread_id: int) -> None:
    """Full thread: messages, linked documents, audit history."""
    try:
        t = _svc(ctx).outreach_show(thread_id)
    except ScannerError as exc:
        raise _fail(exc) from exc
    who = t["person"] or t["owner"] or "?"
    typer.echo(f"#{t['id']} [{t['status']}] {who} -- {t['subject']}")
    typer.echo(f"site={t['site']} docs={t['documents']} level={t['escalation_level']} "
               f"next={t['next_action_at'] or '-'}")
    for m in t["messages"]:
        arrow = "->" if m["direction"] == "out" else "<-"
        stamp = m["sent_at"] or m["created_at"]
        typer.echo(f"\n  {arrow} [{m['status']}] {stamp}"
                   + (f" to {m['recipient']}" if m["recipient"] else ""))
        body = m["body"] or ""
        for line in body.splitlines()[:6]:
            typer.echo(f"     {line}")
        if len(body.splitlines()) > 6:
            typer.echo("     ...")


@outreach_app.command("escalate")
def outreach_escalate(ctx: typer.Context, thread_id: int) -> None:
    """Re-address a silent thread to a manager in the owner org and stage a draft."""
    try:
        res = _svc(ctx).outreach_escalate(thread_id)
    except ScannerError as exc:
        raise _fail(exc) from exc
    typer.echo(f"Escalated to level {res['escalation_level']}: {res['recipient']}")
    _print_draft(res | {"thread_id": thread_id})


@vendor_app.command("bundle")
def vendor_bundle(
    ctx: typer.Context,
    site: str = typer.Argument(..., help="Configured site name."),
    out: str = typer.Option(..., "--out", "-o", help="Folder to write the bundle into."),
) -> None:
    """Copy vendor-routed documents' saved files + manifest.csv into a folder."""
    try:
        res = _svc(ctx).vendor_bundle(site, out)
    except ScannerError as exc:
        raise _fail(exc) from exc
    typer.echo(f"Bundled {res['copied']} file(s) into {res['out']}")
    if res["skipped_no_file"]:
        typer.echo(f"Skipped (no saved copy): {len(res['skipped_no_file'])}")
        for url in res["skipped_no_file"]:
            typer.echo(f"  - {url}")
