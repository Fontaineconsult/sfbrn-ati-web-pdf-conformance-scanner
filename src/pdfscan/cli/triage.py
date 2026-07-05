"""`pdfscan triage <site>` - guided disposition decisions for untriaged documents.

Walks the researched decision tree (U-M / OSU / SFSU / Section 508) question by
question so the outcome is a recorded, auditable rule application -- not a
judgment call. `--auto` stages rule-based proposals (dead links, archive
candidates) and applies them only after one batch confirmation.
"""

from __future__ import annotations

import typer

from pdfscan.config import Settings
from pdfscan.service import ScannerError, ScannerService


def _svc(ctx: typer.Context) -> ScannerService:
    settings: Settings = ctx.obj
    return ScannerService(settings)


def _card(d: dict) -> str:
    return (
        f"\n#{d['id']}  {d['pdf_url']}\n"
        f"   status={d['status']} refs={d['references']} "
        f"violations={d['violations']} playbook={d['playbook'] or '-'} "
        f"priority={d['priority']}"
    )


def triage(
    ctx: typer.Context,
    site: str = typer.Argument(..., help="Configured site name."),
    auto: bool = typer.Option(
        False, "--auto", help="Stage rule-based proposals (dead links, archive) and confirm once."
    ),
    limit: int = typer.Option(0, "--limit", "-n", help="Triage at most N documents (0 = all)."),
) -> None:
    """Triage untriaged documents: guided wizard, or --auto for rule-based batches."""
    svc = _svc(ctx)

    if auto:
        try:
            preview = svc.auto_triage(site, apply=False)
        except ScannerError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1) from exc
        proposals = preview["proposals"]
        if not proposals:
            typer.echo("No auto-triage proposals (no dead links or archive candidates).")
            return
        typer.echo(f"{len(proposals)} proposal(s):")
        for p in proposals:
            typer.echo(f"  #{p['document_id']}  {p['disposition']:<16} {p['reason']}")
            typer.echo(f"      {p['pdf_url']}")
        if not typer.confirm("Apply all?", default=False):
            typer.echo("Nothing applied.")
            return
        applied = svc.auto_triage(site, apply=True)["applied"]
        typer.echo(f"Applied {applied} disposition(s).")
        return

    try:
        pending = svc.list_documents(site, needs_triage=True)
    except ScannerError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc
    if not pending:
        typer.echo("Nothing to triage. (Run verify or `doc sync` first, or all docs are triaged.)")
        return
    if limit:
        pending = pending[:limit]
    typer.echo(f"{len(pending)} document(s) to triage. [s]kip any question, Ctrl-C to stop.\n")

    done = 0
    for d in pending:
        typer.echo(_card(d))
        try:
            disposition, reason, in_use = _walk_tree(d)
        except typer.Abort:
            break
        if disposition is None:
            typer.echo("   skipped")
            continue
        svc.triage_document(
            d["id"], disposition, reason=reason or None, in_active_use=in_use
        )
        typer.echo(f"   -> {disposition}")
        done += 1
    typer.echo(f"\nTriaged {done} of {len(pending)}.")


def _walk_tree(d: dict) -> tuple[str | None, str, bool | None]:
    """The decision tree. Returns (disposition|None-to-skip, reason, in_active_use)."""
    ans = typer.prompt("   Still in active use? [y/n/s]", default="y").strip().lower()
    if ans.startswith("s"):
        return None, "", None
    if ans.startswith("n"):
        return "remove", "not in active use (first triage gate)", False

    if typer.confirm("   Content changes regularly (living document)?", default=False):
        return "convert_to_html", "regularly updated; PDFs break on each edit", True

    if typer.confirm("   Is it a form?", default=d.get("playbook") == "forms"):
        internal = typer.prompt(
            "   Form origin: [i]nternal (rebuild as web form) / [e]xternal government",
            default="i",
        ).strip().lower()
        if internal.startswith("e"):
            return "keep_accommodate", "external government form; accommodate on request", True
        return "rebuild_form", "internal form; rebuild as accessible web form", True

    if typer.confirm("   Text document that could live as a webpage?", default=False):
        return "convert_to_html", "text content; webpage is easier to keep accessible", True

    if typer.confirm(
        "   Reference/recordkeeping only (archive-exemption candidate)?", default=False
    ):
        return "archive_exempt", "reference/recordkeeping; archive per Title II exception", True

    if typer.confirm(
        "   Meaning depends on color/size/shape/position (source redesign needed)?",
        default=False,
    ):
        return "fix_at_source", "sensory-characteristic dependence; owner must fix source", True

    final = typer.prompt(
        "   Disposition: [r]emediate / [a]lternative version / [k]eep+accommodate",
        default="r",
    ).strip().lower()
    if final.startswith("a"):
        return "provide_alternative", "full conformance infeasible; provide alternative", True
    if final.startswith("k"):
        return "keep_accommodate", "keep as-is; accommodate on request", True
    return "remediate", typer.prompt("   Reason (optional)", default="").strip(), True
