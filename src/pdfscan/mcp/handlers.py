"""MCP tool handlers (framework-agnostic, fully testable without the ``mcp`` dep).

Every handler is wrapped by :func:`guard`, which (1) migrates the database on
first use so the tools work against a fresh or older DB, and (2) converts any
exception into a structured ``{"error", "error_type"}`` result so a tool call
never crashes the server. ``server.py`` is a thin FastMCP adapter that registers
these functions; their docstrings become the tool descriptions Claude sees.

Reactor-bound commands (crawl, full pipeline) run via the CLI in a subprocess --
Scrapy installs a Twisted reactor that must not share the MCP server's asyncio
loop. The subprocess inherits the server's resolved DB/config via env vars, so
it always reads and writes the same database the in-process tools do.
"""

from __future__ import annotations

import functools
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pdfscan.service import ScannerError, ScannerService

_SVC: ScannerService | None = None
_DB_READY = False

_EXPORT_EXT = {"csv": "csv", "json": "json", "excel": "xlsx", "html": "html"}

# Agent identity for the audit trail. Outward/destructive actions are staged as
# pending approvals (never executed directly by the agent); everything else is
# logged with this actor plus the authorizing human when PDFSCAN_MCP_USER is set.
_ACTOR = os.environ.get("PDFSCAN_MCP_ACTOR", "agent:mcp")


def _authorized_by() -> str | None:
    return os.environ.get("PDFSCAN_MCP_USER") or None


def _service() -> ScannerService:
    """Cached service (settings are loaded once per server process)."""
    global _SVC
    if _SVC is None:
        _SVC = ScannerService()
    return _SVC


def _ensure_db() -> None:
    """Migrate the configured DB to the current schema, once per process."""
    global _DB_READY
    if _DB_READY:
        return
    from pdfscan.db import migrate, session

    with session(_service().settings.db_path) as conn:
        migrate(conn)
    _DB_READY = True


def reset_state() -> None:
    """Drop cached service/DB state (test hook; safe to call anytime)."""
    global _SVC, _DB_READY
    _SVC = None
    _DB_READY = False


def guard(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a handler: migrate-on-first-use + never raise across the boundary."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            _ensure_db()
            return fn(*args, **kwargs)
        except ScannerError as exc:
            return {"error": str(exc), "error_type": "ScannerError"}
        except Exception as exc:  # tools must never crash the server
            return {"error": str(exc), "error_type": type(exc).__name__}

    return wrapper


def _cli(*args: str) -> dict:
    """Invoke the pdfscan CLI in a subprocess (for reactor-bound commands).

    The subprocess inherits the server's resolved DB path and config file via
    ``PDFSCAN_DB_PATH`` / ``PDFSCAN_CONFIG`` so it targets the same database.
    """
    settings = _service().settings
    env = dict(os.environ)
    env["PDFSCAN_DB_PATH"] = str(settings.db_path)
    if settings.config_path:
        env["PDFSCAN_CONFIG"] = str(settings.config_path)
    proc = subprocess.run(
        [sys.executable, "-m", "pdfscan", *args],
        capture_output=True,
        text=True,
        env=env,
    )
    result = {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "")[-4000:],
        "stderr": (proc.stderr or "")[-1500:],
    }
    if proc.returncode != 0:
        # Keep the guaranteed failure shape ({"error","error_type"}) even for
        # subprocess-backed tools; stdout/stderr stay attached for diagnosis.
        result["error"] = f"pdfscan {' '.join(args)} exited with code {proc.returncode}"
        result["error_type"] = "CLIError"
    return result


# === diagnostics =============================================================
@guard
def doctor() -> dict:
    """Report availability of Java, veraPDF, and Playwright Chromium."""
    return _service().doctor()


@guard
def db_status() -> dict:
    """Return the database path and current schema version."""
    from pdfscan.db import session
    from pdfscan.db.migrations import current_version

    settings = _service().settings
    with session(settings.db_path) as conn:
        version = current_version(conn)
    return {"db_path": str(settings.db_path), "schema_version": version}


@guard
def output_paths() -> dict:
    """Show where outputs are written: database, exports, remediation, scratch.

    Reflects any output_root / per-output overrides, so you can confirm files are
    being saved to the intended (possibly external) location before a run.
    """
    return _service().paths()


@guard
def setup_verapdf(force: bool = False) -> dict:
    """Download + install the bundled veraPDF if missing. Returns its path."""
    return {"verapdf": _service().setup_verapdf(force=force)}


@guard
def quickstart(
    name: str,
    root: str,
    label: str | None = None,
    sites: list[dict] | None = None,
) -> dict:
    """Stand up a ready-to-scan workspace in one call (the core of `pdfscan init`).

    Registers and activates a session named ``name`` at ``root`` (created if
    missing), migrates its database, and optionally adds ``sites`` (each a dict
    with ``name`` + ``seeds`` and any extra add_site keys). Subsequent tool calls
    in this server process target the new workspace. Returns a summary with the
    resolved output paths.
    """
    return _service().quickstart(name, root, label=label, sites=sites)


# === sites ===================================================================
@guard
def list_sites() -> list[dict]:
    """List configured sites with scope, depth, seeds, and PDF counts."""
    return _service().list_sites()


@guard
def add_site(
    name: str,
    seeds: list[str],
    scope: str = "host",
    depth: int = 0,
    render_js: bool = False,
    obey_robots: bool = False,
    include_external_pdfs: bool = False,
    resolvers: list[str] | None = None,
    allowed_hosts: list[str] | None = None,
    path_prefix: str | None = None,
    storage_template: str | None = None,
    notes: str | None = None,
) -> dict:
    """Add or update a site to scan.

    scope = host | subdomain | domain | path. depth 0 = unlimited.
    render_js enables a Playwright (headless browser) render for JS-built pages.
    obey_robots honors robots.txt during the crawl.
    include_external_pdfs also captures PDFs hosted off the site's host.
    resolvers enables special-case link resolution (e.g. ["box"] for Box.com
    share links). allowed_hosts overrides the hosts derived from the seeds
    (subdomain/domain scope). path_prefix restricts a path-scoped crawl.
    storage_template overrides the saved-copy path template. Returns the site id.
    """
    sid = _service().add_site(
        name,
        seeds,
        scope=scope,
        depth=depth,
        render_js=render_js,
        obey_robots=obey_robots,
        include_external_pdfs=include_external_pdfs,
        resolvers=resolvers,
        allowed_hosts=allowed_hosts,
        path_prefix=path_prefix,
        storage_template=storage_template,
        notes=notes,
    )
    return {"id": sid, "name": name}


@guard
def remove_site(name: str) -> dict:
    """Remove a site and its discovered PDFs."""
    return {"removed": _service().remove_site(name), "name": name}


@guard
def show_site(name: str) -> dict:
    """A site's full crawl configuration (seeds, scope, depth, resolvers, ...)."""
    return _service().show_site(name)


@guard
def site_status(name: str) -> dict:
    """Coverage + accessibility + remediation-triage summary for a site.

    Includes discovered/verified counts, the three triage signals
    (good_to_go / fit_for_automated_tagging / needs_manual_remediation), and the
    site's owner + responsible people.
    """
    return _service().status(name)


@guard
def pdf_rules(name: str, url: str, limit: int = 5) -> dict:
    """veraPDF per-rule breakdown for PDFs whose URL contains ``url``.

    Shows each failing clause/test with its ignore-policy verdict (ignored /
    counts / a flag) so you can see *why* a PDF is non-compliant. ``url`` is a
    case-insensitive substring match; ``limit`` caps the PDFs shown.
    """
    return _service().pdf_rules(name, url, limit=limit)


@guard
def session_overview() -> dict:
    """Whole-session overview: one entry per site with scan status, triage, failures.

    Returns ``{session, site_count, sites:[{site, discovered, verified, good_to_go,
    fit_for_automated_tagging, needs_manual_remediation, failures, enabled}], totals}``.
    The single-call way to see, across every site, what is discovered/verified, how
    the PDFs triage, and where crawl/verify failures landed.
    """
    return _service().session_overview()


@guard
def site_failures(name: str | None = None) -> dict:
    """Diagnostic report of recorded crawl/verify failures for a site (or all).

    Pass ``name`` for one site, or omit it for every site in the session. Returns
    aggregate counts (by kind, by HTTP status, by site) plus the parsed failure
    list. Crawl rows like ``crawl <url>: HTTP 403`` are evidence the host blocked
    the crawler (e.g. Cloudflare/Pantheon) rather than the page lacking PDFs.
    """
    return _service().failures(name)


# === crawl / verify / pipeline ===============================================
@guard
def crawl_site(
    name: str,
    max_pages: int | None = None,
    depth: int | None = None,
    timeout_s: int | None = None,
) -> dict:
    """Crawl a site for PDFs (runs in a subprocess; may take minutes).

    max_pages caps pages crawled; depth overrides the site's max depth;
    timeout_s stops the crawl after N seconds. Returns the CLI result.
    """
    args = ["crawl", name]
    if max_pages is not None:
        args += ["--max-pages", str(max_pages)]
    if depth is not None:
        args += ["--depth", str(depth)]
    if timeout_s is not None:
        args += ["--timeout", str(timeout_s)]
    return _cli(*args)


@guard
def verify_site(
    name: str, limit: int | None = None, refresh: bool = False, save: bool = True
) -> dict:
    """Download + veraPDF-verify a site's PDFs (may take minutes).

    limit verifies only the first N unique PDFs; refresh re-verifies
    already-reported PDFs (needed to populate newer signals); save=false skips
    keeping remediation copies. Returns verified/reused/failed counts.
    """
    return _service().verify(name, limit=limit, refresh=refresh, save=save)


@guard
def run_pipeline(
    name: str,
    limit: int | None = None,
    export: list[str] | None = None,
    check_404: bool = False,
    crawl: bool = True,
    verify: bool = True,
    archive: bool = True,
    with_files: bool = False,
) -> dict:
    """Full pipeline: crawl -> verify -> archive (-> export) in a subprocess.

    export accepts csv|json|excel|html (repeatable). check_404 also refreshes
    dead-link status. crawl/verify/archive=false skip that stage. with_files
    copies the needs-remediation PDFs beside an html export and links them.
    Long-running. Returns the CLI result.
    """
    args = ["run", name]
    if not crawl:
        args += ["--no-crawl"]
    if not verify:
        args += ["--no-verify"]
    if not archive:
        args += ["--no-archive"]
    if limit is not None:
        args += ["--limit", str(limit)]
    for fmt in export or []:
        args += ["--export", fmt]
    if check_404:
        args += ["--check-404"]
    if with_files:
        args += ["--with-files"]
    return _cli(*args)


# === export / maintenance ====================================================
@guard
def export_results(
    name: str | None = None,
    fmt: str = "html",
    out: str | None = None,
    all_sites: bool = False,
    with_files: bool = False,
) -> dict:
    """Export results to csv | json | excel | html for one site or all sites.

    ``html`` is a status-demarcated accessibility report. Pass ``name`` for one
    site or ``all_sites=true`` for everything. ``out`` may be omitted (defaults
    to ``<export_dir>/<site>.<ext>``) or relative (resolved under the configured
    export dir). with_files (html only) copies the needs-remediation PDFs into a
    folder beside the report and links each row to its file. Returns the row
    count and the written path.
    """
    svc = _service()
    fmt = (fmt or "html").lower()
    ext = _EXPORT_EXT.get(fmt, fmt)
    if out:
        p = Path(out)
        dest = p if p.is_absolute() else (svc.settings.export_dir / p)
    else:
        dest = svc.settings.export_dir / f"{name or 'all_sites'}.{ext}"
    return svc.export(fmt, dest, name=name, all_sites=all_sites, with_files=with_files)


@guard
def archive_site(name: str) -> dict:
    """Flag likely-archived PDFs for a site using the archive heuristics."""
    return {"archived": _service().archive(name), "name": name}


@guard
def check_404(name: str) -> dict:
    """Refresh dead-link (404) status for a site's PDFs and parent pages."""
    return _service().check_404(name)


@guard
def test_archive_rule(urls: list[str]) -> list[dict]:
    """Dry-run the archive heuristics against URLs (no scan)."""
    return _service().test_archive_rule(urls)


@guard
def evaluate_classifier(path: str, profile: str | None = None) -> dict:
    """Score the classifier against pre-sorted PDFs (calibration).

    ``path`` holds category subfolders (good_to_go / fit_for_automated_tagging /
    needs_manual_remediation, aliases accepted). ``profile`` optionally points at
    a candidate classification.yaml. Returns accuracy, a confusion matrix,
    per-class metrics, and the mismatch list.
    """
    return _service().evaluate(path, profile_path=profile)


# === remediation lifecycle: documents + triage ===============================
@guard
def sync_documents(name: str) -> dict:
    """Create/refresh lifecycle documents for a site from scan evidence.

    Runs automatically after crawl/verify; call it directly after manual DB
    changes. Returns created/verified/compliant/demoted counts.
    """
    return _service().sync_documents(name)


@guard
def list_documents(
    name: str | None = None,
    status: str | None = None,
    assignee: str | None = None,
    needs_triage: bool = False,
    limit: int = 50,
) -> dict:
    """Lifecycle work items, highest priority first.

    Filter by site name, lifecycle status, assignee email, or needs_triage
    (untriaged only). ``limit`` caps rows (0 = all); the response reports the
    total so a capped list is never mistaken for the whole queue.
    """
    docs = _service().list_documents(
        name, status=status, assignee=assignee, needs_triage=needs_triage
    )
    shown = docs if limit == 0 else docs[:limit]
    return {"total": len(docs), "shown": len(shown), "documents": shown}


@guard
def show_document(doc_id: int) -> dict:
    """One document's full card: lifecycle fields, scan signals, audit history."""
    return _service().show_document(doc_id)


@guard
def set_document(
    doc_id: int,
    assignee_email: str | None = None,
    due_date: str | None = None,
    effort_tier: str | None = None,
    route: str | None = None,
    critical_flag: bool | None = None,
    audience: str | None = None,
    playbook: str | None = None,
) -> dict:
    """Update workflow metadata on a document (assignee is a person email;
    route = in_house | vendor | owner; effort_tier = bronze | silver | gold)."""
    fields = {
        k: v
        for k, v in {
            "assignee_email": assignee_email, "due_date": due_date,
            "effort_tier": effort_tier, "route": route,
            "critical_flag": critical_flag, "audience": audience,
            "playbook": playbook,
        }.items()
        if v is not None
    }
    return _service().set_document(doc_id, actor=_ACTOR, **fields)


@guard
def triage_document(
    doc_id: int,
    disposition: str,
    reason: str | None = None,
    in_active_use: bool | None = None,
    audience: str | None = None,
    critical: bool | None = None,
) -> dict:
    """Record a triage decision and move the document to its branch.

    disposition = remediate | convert_to_html | rebuild_form | fix_at_source |
    provide_alternative | archive_exempt | remove | keep_accommodate. Walk the
    decision tree first: unused -> remove; frequently-updated -> convert_to_html;
    internal form -> rebuild_form; sensory/contrast failure -> fix_at_source;
    pre-cutoff reference material -> archive_exempt.
    """
    return _service().triage_document(
        doc_id, disposition, reason=reason, actor=_ACTOR,
        authorized_by=_authorized_by(), in_active_use=in_active_use,
        audience=audience, critical=critical,
    )


@guard
def auto_triage(name: str, apply: bool = False) -> dict:
    """Rule-based triage proposals (dead links -> remove; archive candidates).

    apply=false returns the proposals. apply=true does NOT apply them -- it
    stages the batch as a pending approval for a human to execute
    (two-phase: agents propose, humans commit bulk changes).
    """
    svc = _service()
    if not apply:
        return svc.auto_triage(name, apply=False, actor=_ACTOR)
    preview = svc.auto_triage(name, apply=False, actor=_ACTOR)
    if not preview["proposals"]:
        return {**preview, "staged": False, "note": "nothing to apply"}
    staged = svc.request_approval(
        "apply_auto_triage", {"site": name, "proposal_count": len(preview["proposals"])},
        requested_by=_ACTOR,
    )
    return {**preview, "staged": True, **staged}


@guard
def advance_document(doc_id: int, to_status: str, reason: str | None = None) -> dict:
    """Move a document along its lifecycle branch. Scanner-only states
    (verified/compliant/confirmed_*) are refused -- run recheck_site instead."""
    return _service().advance_document(
        doc_id, to_status, reason=reason, actor=_ACTOR, authorized_by=_authorized_by()
    )


@guard
def document_board(name: str | None = None) -> dict:
    """Status-column counts (the project-management overview) for one site or all."""
    return _service().document_board(name)


# === remediation lifecycle: work queue + QA ===================================
@guard
def claim_next_task(assignee_email: str, name: str | None = None) -> dict:
    """Claim the highest-priority queued document for a worker: assigns it,
    moves it to in_progress, instantiates the playbook checklist, and returns
    the task card. Returns {empty: true} when the queue is empty."""
    card = _service().claim_next(assignee_email, name)
    return card if card is not None else {"empty": True}


@guard
def get_task_card(doc_id: int) -> dict:
    """Task card: document fields, scan signals, checklist with acceptance gate."""
    return _service().task_card(doc_id)


@guard
def answer_checklist(doc_id: int, step_no: int, answer: str, by: str) -> dict:
    """Record one checklist answer (yes | no | na) for worker ``by`` (email).
    All items yes/na + a passed machine check moves the document to QA."""
    return _service().answer_checklist(doc_id, step_no, answer, by=by)


@guard
def verify_task_file(doc_id: int, file_path: str, by: str) -> dict:
    """Machine gate for an edited file: veraPDF + the remediation classifier
    must report good_to_go. Pass stores the report and advances the document."""
    return _service().verify_task_file(doc_id, file_path, by=by)


@guard
def block_task(doc_id: int, reason: str, by: str) -> dict:
    """Return an in-progress document to the queue with a recorded reason."""
    return _service().block_task(doc_id, reason=reason, by=by)


@guard
def qa_next(reviewer_email: str, name: str | None = None) -> dict:
    """Next document awaiting QA that the reviewer did NOT work on (four-eyes).
    Returns {empty: true} when nothing is reviewable."""
    card = _service().qa_next(reviewer_email, name)
    return card if card is not None else {"empty": True}


@guard
def qa_review(doc_id: int, reviewer_email: str, passed: bool, reason: str | None = None) -> dict:
    """QA verdict. Pass -> remediated (reviewer must differ from the worker);
    fail -> back to in_progress with the reason recorded."""
    return _service().qa_review(doc_id, reviewer=reviewer_email, passed=passed, reason=reason)


@guard
def recheck_site(name: str) -> dict:
    """The closed-loop verifier: confirm requested removals via HTTP 404 and
    republished/replaced files by downloading + re-verifying the live URL.
    The ONLY path into confirmed_live / confirmed_removed."""
    return _service().recheck(name)


# === outreach (agents draft; humans send) =====================================
@guard
def outreach_draft(
    template: str,
    owner: str | None = None,
    person: str | None = None,
    site: str | None = None,
    doc_ids: list[int] | None = None,
) -> dict:
    """Open a thread and render a draft message to a document owner.

    template = replace_request | reminder | escalation | removal_confirm.
    Recipient: ``person`` (email) > ``owner`` (key) > the site's owner org.
    Drafting never sends -- request_outreach_send stages the send for approval.
    """
    return _service().outreach_draft(
        template, owner=owner, person=person, site=site, doc_ids=doc_ids, actor=_ACTOR
    )


@guard
def request_outreach_send(message_id: int) -> dict:
    """Stage a drafted outreach message for human approval. Agents can never
    mark outreach as sent directly; a human runs `pdfscan approvals approve`."""
    svc = _service()
    # validate the draft exists before staging
    from pdfscan.db import session as db_session
    from pdfscan.db.repositories import OutreachRepository

    with db_session(svc.settings.db_path) as conn:
        msg = OutreachRepository(conn).get_message(message_id)
    if msg is None:
        raise ScannerError(f"No message #{message_id}")
    if msg["status"] != "draft":
        raise ScannerError(f"Message #{message_id} is '{msg['status']}', not a draft")
    return svc.request_approval(
        "send_outreach", {"message_id": message_id}, requested_by=_ACTOR
    )


@guard
def outreach_log(
    thread_id: int, note: str, next_days: int | None = None, close: bool = False
) -> dict:
    """Record an inbound owner response on a thread (reply, call, meeting)."""
    return _service().outreach_log(
        thread_id, note, next_days=next_days, close=close, actor=_ACTOR
    )


@guard
def outreach_due() -> dict:
    """The chase list: open threads whose follow-up date has arrived."""
    rows = _service().outreach_due()
    return {"total": len(rows), "threads": rows}


@guard
def outreach_list(site: str | None = None, status: str | None = None) -> dict:
    """All outreach threads, optionally filtered by site or status
    (open | responded | escalated | closed)."""
    rows = _service().outreach_list(site=site, status=status)
    return {"total": len(rows), "threads": rows}


@guard
def outreach_show(thread_id: int) -> dict:
    """Full thread: messages, linked documents, audit history."""
    return _service().outreach_show(thread_id)


@guard
def outreach_escalate(thread_id: int) -> dict:
    """Re-address a silent thread to a manager in the owner org and stage an
    escalation draft (still requires request_outreach_send + human approval)."""
    return _service().outreach_escalate(thread_id, actor=_ACTOR)


@guard
def vendor_bundle(name: str, out_dir: str) -> dict:
    """Copy vendor-routed open documents' saved files + manifest.csv into a
    folder for hand-off to a remediation vendor."""
    return _service().vendor_bundle(name, out_dir)


@guard
def list_approvals(status: str | None = "pending") -> dict:
    """Staged agent actions and their verdicts (status: pending | approved |
    rejected | null for all). Use to check whether a human resolved a request."""
    rows = _service().list_approvals(status)
    return {"total": len(rows), "approvals": rows}


# === ownership: owners =======================================================
@guard
def list_owners() -> list[dict]:
    """List site owners (org-level responsible groups) with member/site counts."""
    return _service().list_owners()


@guard
def add_owner(key: str, label: str | None = None, notes: str | None = None) -> dict:
    """Add or update a site owner (e.g. a department / content-manager group)."""
    return {"id": _service().add_owner(key, label=label, notes=notes), "key": key}


@guard
def show_owner(key: str) -> dict:
    """Show an owner's linked sites and member people."""
    detail = _service().show_owner(key)
    if detail is None:
        # Raise through guard so the failure carries the standard
        # {"error","error_type"} shape like every other not-found case.
        raise ScannerError(f"No such owner '{key}'")
    return detail


@guard
def remove_owner(key: str) -> dict:
    """Remove an owner (its sites are left without an owner; memberships drop)."""
    return {"removed": _service().remove_owner(key), "key": key}


@guard
def set_site_owner(name: str, owner_key: str | None = None) -> dict:
    """Assign a site's owner org by key, or clear it with owner_key=null."""
    _service().set_site_owner(name, owner_key)
    return {"site": name, "owner": owner_key}


@guard
def whois(name: str) -> dict:
    """Who is responsible for a site: owner org + member people (managers first)."""
    return _service().whois(name)


# === ownership: people =======================================================
@guard
def list_people() -> list[dict]:
    """List people with their email and manager flag."""
    return _service().list_people()


@guard
def add_person(
    employee_id: str, full_name: str, email: str | None = None, is_manager: bool = False
) -> dict:
    """Add or update a person (responsible individual)."""
    pid = _service().add_person(employee_id, full_name, email=email, is_manager=is_manager)
    return {"id": pid, "employee_id": employee_id}


@guard
def remove_person(employee_id: str) -> dict:
    """Remove a person and their owner memberships."""
    return {"removed": _service().remove_person(employee_id), "employee_id": employee_id}


@guard
def assign_person(employee_id: str, owner_key: str) -> dict:
    """Make a person a member of an owner org (idempotent)."""
    added = _service().assign_person(employee_id, owner_key)
    return {"assigned": added, "employee_id": employee_id, "owner": owner_key}


@guard
def unassign_person(employee_id: str, owner_key: str) -> dict:
    """Remove a person's membership in an owner org."""
    removed = _service().unassign_person(employee_id, owner_key)
    return {"removed": removed, "employee_id": employee_id, "owner": owner_key}


@guard
def import_people(
    sites: str | None = None,
    employees: str | None = None,
    managers: str | None = None,
    assignments: str | None = None,
) -> dict:
    """Bulk-import owners/people/assignments from CSV files (each path optional).

    sites.csv (Domain, Security_Group), employees.csv (Full Name, Employee ID,
    Email), managers.csv (one Employee ID per line), site_assignments.csv
    (Security_Group, Name, Employee ID, Email). Returns created counts plus any
    unmatched/ambiguous domains for follow-up.
    """
    return _service().import_people(
        sites=sites, employees=employees, managers=managers, assignments=assignments
    )


# All handlers, in a sensible presentation order, for the server to register.
TOOLS: list[Callable[..., Any]] = [
    doctor,
    db_status,
    output_paths,
    setup_verapdf,
    quickstart,
    list_sites,
    add_site,
    remove_site,
    show_site,
    site_status,
    session_overview,
    pdf_rules,
    site_failures,
    crawl_site,
    verify_site,
    run_pipeline,
    export_results,
    archive_site,
    check_404,
    test_archive_rule,
    evaluate_classifier,
    # lifecycle: documents + triage
    sync_documents,
    list_documents,
    show_document,
    set_document,
    triage_document,
    auto_triage,
    advance_document,
    document_board,
    # lifecycle: work queue + QA + closed loop
    claim_next_task,
    get_task_card,
    answer_checklist,
    verify_task_file,
    block_task,
    qa_next,
    qa_review,
    recheck_site,
    # outreach (agents draft; humans approve sends)
    outreach_draft,
    request_outreach_send,
    outreach_log,
    outreach_due,
    outreach_list,
    outreach_show,
    outreach_escalate,
    vendor_bundle,
    list_approvals,
    # ownership
    list_owners,
    add_owner,
    show_owner,
    remove_owner,
    set_site_owner,
    whois,
    list_people,
    add_person,
    remove_person,
    assign_person,
    unassign_person,
    import_people,
]
