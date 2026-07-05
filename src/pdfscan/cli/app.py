"""pdfscan command-line interface (Typer).

Sub-apps (site/crawl/verify/run/export/status/archive/db/setup) are registered
here as their modules come online. Each ultimately delegates to
``pdfscan.service.facade.ScannerService`` so the CLI, MCP server, and Skill
share one implementation.
"""

from __future__ import annotations

from pathlib import Path

import typer

from pdfscan import __version__
from pdfscan.cli.approvals import approvals_app
from pdfscan.cli.archive import archive_app
from pdfscan.cli.crawl import crawl
from pdfscan.cli.db import db_app
from pdfscan.cli.doc import doc_app
from pdfscan.cli.evaluate import evaluate
from pdfscan.cli.export import export_app
from pdfscan.cli.failures import failures
from pdfscan.cli.init import init
from pdfscan.cli.outreach import outreach_app, vendor_app
from pdfscan.cli.owner import owner_app
from pdfscan.cli.people import people_app
from pdfscan.cli.person import person_app, whois
from pdfscan.cli.run import run
from pdfscan.cli.serve import serve
from pdfscan.cli.session import session_app
from pdfscan.cli.setup import doctor, setup_verapdf
from pdfscan.cli.shell import shell_entry
from pdfscan.cli.site import site_app
from pdfscan.cli.status import check_404, rules, status
from pdfscan.cli.triage import triage
from pdfscan.cli.verify import verify
from pdfscan.cli.work import check, next_task, qa_app, recheck, task_app
from pdfscan.config import SessionError, load_settings

app = typer.Typer(
    name="pdfscan",
    help="Crawl websites for PDFs and verify accessibility with veraPDF.",
    no_args_is_help=True,
    add_completion=False,
)

app.add_typer(db_app, name="db")
app.add_typer(session_app, name="session")
app.add_typer(site_app, name="site")
app.add_typer(owner_app, name="owner")
app.add_typer(person_app, name="person")
app.add_typer(people_app, name="people")
app.add_typer(export_app, name="export")
app.add_typer(archive_app, name="archive")
app.add_typer(doc_app, name="doc")
app.add_typer(task_app, name="task")
app.add_typer(qa_app, name="qa")
app.add_typer(outreach_app, name="outreach")
app.add_typer(vendor_app, name="vendor")
app.add_typer(approvals_app, name="approvals")
app.command("init")(init)
app.command("crawl")(crawl)
app.command("verify")(verify)
app.command("run")(run)
app.command("status")(status)
app.command("triage")(triage)
app.command("next")(next_task)
app.command("check")(check)
app.command("recheck")(recheck)
app.command("failures")(failures)
app.command("rules")(rules)
app.command("eval")(evaluate)
app.command("whois")(whois)
app.command("check-404")(check_404)
app.command("setup-verapdf")(setup_verapdf)
app.command("doctor")(doctor)
app.command("serve")(serve)
# Hidden entry the per-session launcher (pdfscan-shell.cmd) invokes; not for direct use.
app.command("_shell", hidden=True)(shell_entry)


@app.callback()
def main(
    ctx: typer.Context,
    config: Path | None = typer.Option(
        None, "--config", help="Path to settings.yaml (default: ./config/settings.yaml)."
    ),
    db: Path | None = typer.Option(None, "--db", help="Override the SQLite database path."),
    session: str | None = typer.Option(
        None, "--session", help="Use a registered scan session (its workspace) for this run."
    ),
    session_root: Path | None = typer.Option(
        None, "--session-root", help="Use an ad-hoc workspace root for this run (no registration)."
    ),
    output_root: Path | None = typer.Option(
        None, "--output-root", help="Relocate ALL outputs (db/exports/remediation/scratch) here."
    ),
    export_dir: Path | None = typer.Option(
        None, "--export-dir", help="Override where reports/exports are written."
    ),
    storage_root: Path | None = typer.Option(
        None, "--storage-root", help="Override where saved PDF copies are written."
    ),
    verbose: bool = typer.Option(False, "-v", "--verbose", help="Verbose logging."),
) -> None:
    """Load layered settings and stash them on the context for sub-commands."""
    overrides: dict = {}
    if db is not None:
        overrides["database"] = {"path": str(db)}
    paths_over: dict = {}
    if output_root is not None:
        paths_over["output_root"] = str(output_root)
    if export_dir is not None:
        paths_over["export_dir"] = str(export_dir)
    if paths_over:
        overrides["paths"] = paths_over
    if storage_root is not None:
        overrides["storage"] = {"root": str(storage_root)}
    if verbose:
        overrides["logging"] = {"level": "DEBUG"}
    try:
        ctx.obj = load_settings(
            config_path=config,
            overrides=overrides,
            session=session,
            session_root=str(session_root) if session_root else None,
        )
    except SessionError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def paths(ctx: typer.Context) -> None:
    """Show where each output (database, exports, remediation, scratch) will be written."""
    settings = ctx.obj
    resolved = settings.output_paths()
    if resolved.get("session"):
        typer.echo(f"session     : {resolved['session']}")
    root = resolved["output_root"]
    typer.echo(f"output_root : {root or '(project root: ' + str(settings.base_dir) + ')'}")
    for key in ("database", "exports", "remediation", "scratch", "verapdf"):
        typer.echo(f"{key:12}: {resolved[key]}")


@app.command()
def version() -> None:
    """Print the pdfscan version."""
    typer.echo(f"pdfscan {__version__}")


if __name__ == "__main__":
    app()
