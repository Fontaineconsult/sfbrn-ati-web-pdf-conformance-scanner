"""Worker + QA command surface: `pdfscan next / check / task ... / qa ... / recheck`.

Deliberately tiny for lightly trained workers: claim a card (`next`), do the
work in Acrobat, walk the checklist (`check`), machine-verify the edited file
(`task verify`), or hand it back (`task block`). QA gets `qa next / pass / fail`.
Triage and outreach stay with the architect.
"""

from __future__ import annotations

import os

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService

task_app = typer.Typer(help="Worker actions on a claimed document.")
qa_app = typer.Typer(help="QA review of remediated documents (four-eyes).")


def _svc(ctx: typer.Context) -> ScannerService:
    settings: Settings = ctx.obj
    return ScannerService(settings)


def _me(me: str | None) -> str:
    email = me or os.environ.get("PDFSCAN_ME")
    if not email:
        typer.echo("Who are you? Pass --me <email> or set PDFSCAN_ME.")
        raise typer.Exit(code=1)
    return email


def _print_card(card: dict) -> None:
    typer.echo(f"\n#{card['id']}  {card['pdf_url']}")
    typer.echo(f"  site={card['site']}  status={card['status']}  "
               f"disposition={card['disposition']}  playbook={card['playbook'] or 'standard'}")
    sig = card.get("signals") or {}
    typer.echo(f"  signals: violations={sig.get('violations')} tagged={sig.get('tagged')} "
               f"image_only={sig.get('image_only')} form={sig.get('has_form')} "
               f"tables={sig.get('has_table')} pages={sig.get('page_count')}")
    if sig.get("local_path"):
        typer.echo(f"  saved copy: {sig['local_path']}")
    items = card.get("checklist") or []
    if items:
        typer.echo("  checklist:")
        for i in items:
            mark = {"yes": "x", "na": "-", "no": "!"}.get(i["answer"] or "", " ")
            typer.echo(f"    [{mark}] {i['step_no']:>2}. {i['prompt']}")
    gate = card.get("gate") or {}
    if gate:
        state = "COMPLETE" if gate["complete"] else (
            f"open: {len(gate['unanswered'])} unanswered"
            + (f", blocked by 'no' on {gate['blocked_by_no']}" if gate["blocked_by_no"] else "")
        )
        typer.echo(f"  gate: {state}")


def next_task(
    ctx: typer.Context,
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
    site: str = typer.Option(None, "--site", help="Limit to one site."),
) -> None:
    """Claim the highest-priority queued document and print its task card."""
    email = _me(me)
    try:
        card = _svc(ctx).claim_next(email, site)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    if card is None:
        typer.echo("Queue is empty. Nice.")
        return
    _print_card(card)
    typer.echo(f"\nYours. Work the file, then: pdfscan check {card['id']} "
               f"and pdfscan task verify {card['id']} --file <edited.pdf>")


def check(
    ctx: typer.Context,
    doc_id: int,
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
) -> None:
    """Walk the unanswered checklist items (answers: y / n / na / s to skip)."""
    email = _me(me)
    svc = _svc(ctx)
    try:
        card = svc.task_card(doc_id)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    pending = [i for i in card.get("checklist") or [] if i["answer"] is None]
    if not pending:
        _print_card(card)
        return
    result = None
    for item in pending:
        ans = typer.prompt(
            f"{item['step_no']:>2}. {item['prompt']} [y/n/na/s]", default="s"
        ).strip().lower()
        if ans.startswith("s"):
            continue
        mapped = {"y": "yes", "n": "no", "na": "na"}.get(ans)
        if mapped is None:
            typer.echo("   (unrecognized, skipped)")
            continue
        result = svc.answer_checklist(doc_id, item["step_no"], mapped, by=email)
    gate = (result or {}).get("gate") or svc.task_card(doc_id)["gate"]
    if gate["complete"]:
        typer.echo("Checklist complete. Run: pdfscan task verify "
                   f"{doc_id} --file <edited.pdf>")
    elif gate["blocked_by_no"]:
        typer.echo(f"Blocked by 'no' on step(s) {gate['blocked_by_no']} -- fix and re-check.")
    else:
        typer.echo(f"{len(gate['unanswered'])} item(s) still unanswered.")


@task_app.command("verify")
def task_verify(
    ctx: typer.Context,
    doc_id: int,
    file: str = typer.Option(..., "--file", help="Path to your edited PDF."),
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
) -> None:
    """Machine gate: veraPDF + classifier must pass your edited file."""
    email = _me(me)
    try:
        res = _svc(ctx).verify_task_file(doc_id, file, by=email)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    if res["passed"]:
        typer.echo(f"PASS ({res['reason']}). Status: {res['status']}.")
        if res["status"] == "auto_check_passed":
            typer.echo(f"Finish the checklist to reach QA: pdfscan check {doc_id}")
    else:
        typer.echo(
            f"FAIL: {res['label']} -- {res['reason']} "
            f"(violations={res['violations']}). Keep working and re-verify."
        )
        raise typer.Exit(code=1)


@task_app.command("block")
def task_block(
    ctx: typer.Context,
    doc_id: int,
    reason: str = typer.Option(..., "--reason", help="Why you can't proceed."),
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
) -> None:
    """Return a document to the queue with a reason (architect will see it)."""
    email = _me(me)
    try:
        _svc(ctx).block_task(doc_id, reason=reason, by=email)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    typer.echo(f"#{doc_id} returned to queue: {reason}")


@qa_app.command("next")
def qa_next(
    ctx: typer.Context,
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
    site: str = typer.Option(None, "--site", help="Limit to one site."),
) -> None:
    """Show the next document awaiting QA that you did not work on."""
    email = _me(me)
    card = _svc(ctx).qa_next(email, site)
    if card is None:
        typer.echo("Nothing awaiting your review.")
        return
    _print_card(card)
    typer.echo(f"\nReview the file, then: pdfscan qa pass {card['id']} "
               f"or pdfscan qa fail {card['id']} --reason '...'")


@qa_app.command("pass")
def qa_pass(
    ctx: typer.Context,
    doc_id: int,
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
) -> None:
    """Approve the remediated artifact (you must not be its worker)."""
    email = _me(me)
    try:
        res = _svc(ctx).qa_review(doc_id, reviewer=email, passed=True)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    typer.echo(f"#{doc_id} -> {res['status']}. Republish it, then "
               f"`pdfscan doc advance {doc_id} awaiting_republish` and later `pdfscan recheck`.")


@qa_app.command("fail")
def qa_fail(
    ctx: typer.Context,
    doc_id: int,
    reason: str = typer.Option(..., "--reason", help="What must be fixed."),
    me: str = typer.Option(None, "--me", help="Your email (or set PDFSCAN_ME)."),
) -> None:
    """Send the document back to the worker with a recorded reason."""
    email = _me(me)
    try:
        res = _svc(ctx).qa_review(doc_id, reviewer=email, passed=False, reason=reason)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    typer.echo(f"#{doc_id} -> {res['status']} (reason recorded)")


def recheck(
    ctx: typer.Context,
    site: str = typer.Argument(..., help="Configured site name."),
) -> None:
    """Confirm human work against the live site (removals via HEAD, replaced/
    republished files by download + re-verify). The only way documents reach
    confirmed_live / confirmed_removed."""
    try:
        counts = _svc(ctx).recheck(site)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Rechecked {counts['checked']}: confirmed_live={counts['confirmed_live']} "
        f"confirmed_removed={counts['confirmed_removed']} "
        f"still_failing={counts['still_failing']} unchanged={counts['unchanged']} "
        f"errors={counts['errors']}"
    )
