"""ScannerService: high-level operations returning plain dict/JSON-friendly data.

This is the single place that wires the layers together. The CLI, an MCP server,
and a Skill are all thin adapters over these methods, so behavior stays identical
regardless of how pdfscan is driven.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pdfscan.config import Settings, load_ignore_profiles, load_settings
from pdfscan.db import session
from pdfscan.db.repositories import (
    ApprovalRepository,
    ChecklistRepository,
    DocumentRepository,
    EventRepository,
    FailureRepository,
    OutreachRepository,
    PdfRepository,
    PersonRepository,
    ReportRepository,
    SiteOwnerRepository,
    SiteRepository,
)
from pdfscan.db.repositories.failures import classify_failure
from pdfscan.exporters import (
    collapse_references,
    collect_rows,
    export_csv,
    export_excel,
    export_html,
    export_json,
)
from pdfscan.models import Person, Site, SiteConfig, SiteOwner
from pdfscan.pipeline.archive import apply_archive_flags, explain, rules_from_settings
from pdfscan.utils.urls import derive_path_prefix, ensure_scheme, host_of, normalize_path_prefix

_EXPORTERS = {"csv": export_csv, "json": export_json, "excel": export_excel, "html": export_html}


class ScannerError(RuntimeError):
    pass


class ScannerService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()

    # -- sites ------------------------------------------------------------------
    def add_site(
        self,
        name: str,
        seeds: list[str],
        *,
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
    ) -> int:
        if scope not in {"host", "subdomain", "domain", "path"}:
            raise ScannerError("scope must be host|subdomain|domain|path")
        seeds = [ensure_scheme(s) for s in seeds if s and s.strip()]
        if not seeds:
            raise ScannerError("at least one non-empty seed URL is required")
        allowed = allowed_hosts or [h for h in (host_of(s) for s in seeds) if h]
        # Path scope = "anything under this sub-route". Normalize an explicit
        # prefix, else derive it from the seed's own folder so `--scope path`
        # works without a separate `--path-prefix`.
        path_prefix = normalize_path_prefix(path_prefix)
        if scope == "path" and not path_prefix:
            path_prefix = derive_path_prefix(seeds[0])
        cfg = SiteConfig(
            seeds=list(seeds),
            allowed_hosts=allowed,
            scope=scope,
            max_depth=depth,
            render_js=render_js,
            obey_robots=obey_robots,
            include_external_pdfs=include_external_pdfs,
            resolvers=resolvers,
            path_prefix=path_prefix,
            storage_template=storage_template,
        )
        with session(self.settings.db_path) as conn:
            return SiteRepository(conn).upsert(Site(id=None, name=name, config=cfg, notes=notes))

    def list_sites(self) -> list[dict]:
        with session(self.settings.db_path) as conn:
            repo = SiteRepository(conn)
            pdfs = PdfRepository(conn)
            return [
                {
                    "name": s.name,
                    "scope": s.config.scope,
                    "depth": s.config.max_depth,
                    "seeds": s.config.seeds,
                    "enabled": s.enabled,
                    "pdfs": pdfs.count_unique(s.id),
                }
                for s in repo.list()
            ]

    def remove_site(self, name: str) -> bool:
        with session(self.settings.db_path) as conn:
            return SiteRepository(conn).remove(name)

    def show_site(self, name: str) -> dict[str, Any]:
        """A site's full configuration (mirrors `pdfscan site show`)."""
        with session(self.settings.db_path) as conn:
            site = SiteRepository(conn).get_by_name(name)
            if not site:
                raise ScannerError(f"No such site '{name}'")
            owner = SiteOwnerRepository(conn).get_by_id(site.owner_id) if site.owner_id else None
        return {
            "name": site.name,
            "enabled": site.enabled,
            "owner": owner.key if owner else None,
            "notes": site.notes,
            "config": dataclasses.asdict(site.config),
        }

    def _require_site(self, name: str) -> Site:
        with session(self.settings.db_path) as conn:
            site = SiteRepository(conn).get_by_name(name)
        if not site:
            raise ScannerError(f"No such site '{name}'")
        return site

    # -- crawl ------------------------------------------------------------------
    def crawl(self, name: str, overrides: dict[str, Any] | None = None) -> dict[str, int]:
        site = self._require_site(name)
        from pdfscan.scraper.runner import crawl_site

        return crawl_site(site, self.settings, overrides or None)

    # -- verify -----------------------------------------------------------------
    def _verapdf_cmd(self) -> str:
        from pdfscan.verapdf_dist import resolve_verapdf

        cmd = resolve_verapdf(self.settings)
        if not cmd:
            raise ScannerError("veraPDF not installed. Run setup_verapdf() / `pdfscan setup-verapdf`.")
        return cmd

    def _ignore_profiles(self):
        path = self.settings.resolve_path(
            self.settings.get("verapdf.ignore_profiles") or "config/ignore_profiles.yaml"
        )
        return load_ignore_profiles(path)

    def _classification_profile(self):
        from pdfscan.config import load_classification_profile

        path = self.settings.resolve_path(
            self.settings.get("classification.profile") or "config/classification.yaml"
        )
        return load_classification_profile(path)

    def verify(
        self,
        name: str,
        *,
        limit: int | None = None,
        save: bool = True,
        refresh: bool = False,
        progress: Callable[[int, int, dict[str, int]], None] | None = None,
    ) -> dict[str, int]:
        cmd = self._verapdf_cmd()
        ignore = self._ignore_profiles()
        from pdfscan.pdf.verify import verify_site

        with session(self.settings.db_path) as conn:
            site = SiteRepository(conn).get_by_name(name)
            if not site:
                raise ScannerError(f"No such site '{name}'")
            pdfs = PdfRepository(conn)
            rows = pdfs.list_by_site(site.id) if refresh else pdfs.list_unverified(site.id)
            if limit:
                # Limit counts unique PDFs (rows are per-reference); keep every
                # reference row of a selected URL so they all get marked verified.
                picked: set[str] = set()
                limited = []
                for r in rows:
                    if r.pdf_url not in picked:
                        if len(picked) >= limit:
                            continue
                        picked.add(r.pdf_url)
                    limited.append(r)
                rows = limited
            template = site.config.storage_template or str(self.settings.get("storage.template"))
            counts = verify_site(
                conn, rows, self.settings, cmd, ignore,
                site_name=site.name, storage_template=template, save=save,
                workers=int(self.settings.get("verify.download_workers", 8)),
                batch_size=int(self.settings.get("verify.batch_size", 50)),
                progress=progress,
            )
            # Closed loop: fold the fresh evidence into the lifecycle documents.
            from pdfscan.lifecycle import sync_site_documents

            sync_site_documents(conn, site.id, self.settings)
            return counts

    # -- maintenance ------------------------------------------------------------
    def archive(self, name: str) -> int:
        site = self._require_site(name)
        rules = rules_from_settings(self.settings)
        with session(self.settings.db_path) as conn:
            return apply_archive_flags(conn, site.id, rules)

    def test_archive_rule(self, urls: list[str]) -> list[dict]:
        rules = rules_from_settings(self.settings)
        return [{"url": u, "archived": explain(u, rules) is not None, "reason": explain(u, rules)} for u in urls]

    def check_404(self, name: str) -> dict[str, int]:
        site = self._require_site(name)
        from pdfscan.pipeline.status import refresh_404

        with session(self.settings.db_path) as conn:
            return refresh_404(conn, site.id, self.settings)

    def status(self, name: str) -> dict[str, Any]:
        from pdfscan.classify import Label, classify_rows

        ignore = self._ignore_profiles()
        profile = self._classification_profile()
        with session(self.settings.db_path) as conn:
            site = SiteRepository(conn).get_by_name(name)
            if not site:
                raise ScannerError(f"No such site '{name}'")
            references = PdfRepository(conn).export_rows(site.id)
            n_fail = FailureRepository(conn).count_by_site(site.id)
            cls = classify_rows(conn, references, ignore, profile)
            owner = SiteOwnerRepository(conn).get_by_id(site.owner_id) if site.owner_id else None
            responsible = [
                {"name": p.full_name, "email": p.email, "is_manager": p.is_manager}
                for p in SiteRepository(conn).responsible_people(site.id)
            ]
        # Count over unique PDFs; ``references`` (rows) is reported separately so the
        # link-graph multiplicity is visible without inflating the document counts.
        rows = collapse_references(references)
        verified = [r for r in rows if r["violations"] is not None]

        def _count(label: Label) -> int:
            return sum(1 for r in rows if cls[(r.get("site"), r["pdf_url"])].label is label)

        return {
            "site": name,
            "discovered": len(rows),
            "references": len(references),
            "offsite": sum(1 for r in rows if r["offsite"]),
            "via_resolver": sum(1 for r in rows if r["via_resolver"]),
            "archived": sum(1 for r in rows if r["archived"]),
            "verified": len(verified),
            "untagged": sum(1 for r in verified if not r["tagged"]),
            "image_only": sum(1 for r in verified if r["image_only"]),
            "with_violations": sum(1 for r in verified if (r["violations"] or 0) > 0),
            "likely_passing": sum(1 for r in verified if (r["violations"] or 0) == 0 and r["tagged"]),
            "good_to_go": _count(Label.good_to_go),
            "fit_for_automated_tagging": _count(Label.fit_for_automated_tagging),
            "needs_manual_remediation": _count(Label.needs_manual_remediation),
            "owner": owner.key if owner else None,
            "owner_label": owner.label if owner else None,
            "responsible": responsible,
            "failures": n_fail,
        }

    def session_overview(self) -> dict[str, Any]:
        """One-row-per-site summary for the whole session (scan status + triage + failures).

        Computed in a single pass: all PDF rows are loaded and classified once
        (rule lookups cache by file hash), and failure counts come from one
        grouped query -- so this scales to a session with 100+ sites cheaply.
        Sites with no PDFs are still listed (their failure count is the signal a
        crawl was blocked or found nothing).
        """
        from collections import Counter

        from pdfscan.classify import Label, classify_rows

        ignore = self._ignore_profiles()
        profile = self._classification_profile()
        with session(self.settings.db_path) as conn:
            sites = SiteRepository(conn).list()
            all_rows = PdfRepository(conn).export_rows(None)
            cls = classify_rows(conn, all_rows, ignore, profile)
            fail_counts = FailureRepository(conn).counts_by_site()

        rows_by_site: dict[str, list[dict]] = {}
        for r in all_rows:
            rows_by_site.setdefault(r["site"], []).append(r)

        sites_out: list[dict[str, Any]] = []
        totals: Counter = Counter()
        for site in sites:
            references = rows_by_site.get(site.name, [])
            rows = collapse_references(references)  # one per unique PDF
            verified = sum(1 for r in rows if r["violations"] is not None)

            def _count(label: Label, rows: list[dict] = rows) -> int:
                return sum(
                    1 for r in rows if cls[(r.get("site"), r["pdf_url"])].label is label
                )

            entry: dict[str, Any] = {
                "site": site.name,
                "enabled": site.enabled,
                "discovered": len(rows),
                "references": len(references),
                "verified": verified,
                "good_to_go": _count(Label.good_to_go),
                "fit_for_automated_tagging": _count(Label.fit_for_automated_tagging),
                "needs_manual_remediation": _count(Label.needs_manual_remediation),
                "failures": fail_counts.get(site.id, 0),
            }
            sites_out.append(entry)
            for key in (
                "discovered",
                "references",
                "verified",
                "good_to_go",
                "fit_for_automated_tagging",
                "needs_manual_remediation",
                "failures",
            ):
                totals[key] += entry[key]

        return {
            "session": self.settings.output_paths().get("session"),
            "site_count": len(sites),
            "sites": sites_out,
            "totals": dict(totals),
        }

    # -- remediation lifecycle ---------------------------------------------------
    def _policy(self):
        from pdfscan.config import load_policy

        return load_policy(self.settings.resolve_path("config/policy.yaml"))

    @staticmethod
    def _default_actor() -> str:
        import getpass

        return f"human:{getpass.getuser()}"

    def sync_documents(self, name: str) -> dict[str, int]:
        """Create/refresh lifecycle documents for a site from scanner evidence."""
        from pdfscan.lifecycle import sync_site_documents

        site = self._require_site(name)
        with session(self.settings.db_path) as conn:
            return sync_site_documents(conn, site.id, self.settings)

    def _document_rows(self, conn, site_id: int | None) -> dict[str, dict]:
        """Collapsed export rows keyed (site, pdf_url) -- signal source for
        priority scoring and document cards."""
        rows = collapse_references(PdfRepository(conn).export_rows(site_id))
        return {(r.get("site"), r["pdf_url"]): r for r in rows}

    def list_documents(
        self,
        name: str | None = None,
        *,
        status: str | None = None,
        assignee: str | None = None,
        needs_triage: bool = False,
    ) -> list[dict[str, Any]]:
        """Lifecycle work items with read-time priority, highest first."""
        from pdfscan.lifecycle import priority_score
        from pdfscan.models import DocStatus

        policy = self._policy()
        site = self._require_site(name) if name else None
        with session(self.settings.db_path) as conn:
            docs = DocumentRepository(conn).list(
                site_id=site.id if site else None,
                status=DocStatus(status) if status else None,
                assignee_email=assignee,
                needs_triage=needs_triage,
            )
            site_names = {s.id: s.name for s in SiteRepository(conn).list()}
            rows = self._document_rows(conn, site.id if site else None)

        out = []
        for d in docs:
            row = rows.get((site_names.get(d.site_id), d.pdf_url), {})
            score = priority_score(
                policy=policy,
                references=row.get("references") or 0,
                violations=row.get("violations"),
                has_form=bool(row.get("has_form")),
                image_only=bool(row.get("image_only")),
                critical_flag=d.critical_flag,
            )
            out.append(
                {
                    "id": d.id,
                    "site": site_names.get(d.site_id),
                    "pdf_url": d.pdf_url,
                    "status": d.status.value,
                    "disposition": d.disposition.value if d.disposition else None,
                    "priority": score,
                    "references": row.get("references") or 0,
                    "violations": row.get("violations"),
                    "playbook": d.playbook,
                    "assignee": d.assignee_email,
                    "due_date": d.due_date,
                    "first_seen_at": d.first_seen_at,
                }
            )
        out.sort(key=lambda r: r["priority"], reverse=True)
        return out

    def show_document(self, doc_id: int) -> dict[str, Any]:
        """One document's full card: lifecycle fields, scan signals, audit log."""
        with session(self.settings.db_path) as conn:
            doc = DocumentRepository(conn).get(doc_id)
            if doc is None:
                raise ScannerError(f"No document #{doc_id}")
            site = SiteRepository(conn).get_by_id(doc.site_id)
            rows = self._document_rows(conn, doc.site_id)
            events = EventRepository(conn).list_for("document", doc_id)
        row = rows.get((site.name if site else None, doc.pdf_url), {})
        return {
            **dataclasses.asdict(doc),
            "status": doc.status.value,
            "disposition": doc.disposition.value if doc.disposition else None,
            "site": site.name if site else None,
            "signals": {
                k: row.get(k)
                for k in (
                    "references", "violations", "tagged", "image_only",
                    "has_form", "has_table", "page_count", "archived", "pdf_404",
                    "file_hash", "local_path",
                )
            },
            "events": events,
        }

    def set_document(
        self, doc_id: int, *, actor: str | None = None, **fields: Any
    ) -> dict[str, Any]:
        """Update workflow metadata (assignee/route/tier/due/critical/...).
        Assignees are identified by person email; unknown emails are accepted
        but flagged so a typo cannot silently orphan work."""
        actor = actor or self._default_actor()
        warning = None
        with session(self.settings.db_path) as conn:
            repo = DocumentRepository(conn)
            if repo.get(doc_id) is None:
                raise ScannerError(f"No document #{doc_id}")
            email = fields.get("assignee_email")
            if email and PersonRepository(conn).get_by_email(email) is None:
                warning = f"no person with email '{email}' (add with: pdfscan person add)"
            try:
                written = repo.set_fields(doc_id, **fields)
            except ValueError as exc:
                raise ScannerError(str(exc)) from exc
            if written:
                EventRepository(conn).add(
                    "document", doc_id, "field_change", actor, detail=written
                )
        return {"id": doc_id, "updated": written, "warning": warning}

    def triage_document(
        self,
        doc_id: int,
        disposition: str,
        *,
        reason: str | None = None,
        actor: str | None = None,
        authorized_by: str | None = None,
        in_active_use: bool | None = None,
        audience: str | None = None,
        critical: bool | None = None,
    ) -> dict[str, Any]:
        """Record a triage decision and move the document to its branch."""
        from pdfscan.lifecycle import TransitionError, record_triage
        from pdfscan.models import Disposition

        actor = actor or self._default_actor()
        try:
            disp = Disposition(disposition)
        except ValueError as exc:
            valid = ", ".join(d.value for d in Disposition)
            raise ScannerError(f"unknown disposition '{disposition}' (one of: {valid})") from exc
        with session(self.settings.db_path) as conn:
            repo = DocumentRepository(conn)
            doc = repo.get(doc_id)
            if doc is None:
                raise ScannerError(f"No document #{doc_id}")
            extra: dict[str, Any] = {}
            if in_active_use is not None:
                extra["in_active_use"] = in_active_use
            if audience is not None:
                extra["audience"] = audience
            if critical is not None:
                extra["critical_flag"] = critical
            if extra:
                repo.set_fields(doc_id, **extra)
            try:
                new_status = record_triage(
                    conn, doc, disp, actor=actor, reason=reason, authorized_by=authorized_by
                )
            except TransitionError as exc:
                raise ScannerError(str(exc)) from exc
        return {"id": doc_id, "disposition": disp.value, "status": new_status.value}

    def auto_triage(
        self, name: str, *, apply: bool = False, actor: str | None = None
    ) -> dict[str, Any]:
        """Rule-based disposition proposals (dead URL -> remove, archive
        heuristics + pre-cutoff -> archive_exempt). ``apply=False`` only lists
        them; the CLI confirms the batch before re-calling with ``apply=True``."""
        from pdfscan.lifecycle import auto_proposals, record_triage

        actor = actor or self._default_actor()
        policy = self._policy()
        site = self._require_site(name)
        with session(self.settings.db_path) as conn:
            docs = DocumentRepository(conn).list(site_id=site.id, needs_triage=True)
            rows = collapse_references(PdfRepository(conn).export_rows(site.id))
            proposals = auto_proposals(docs, {r["pdf_url"]: r for r in rows}, policy)
            applied = 0
            if apply:
                repo = DocumentRepository(conn)
                for p in proposals:
                    doc = repo.get(p.document_id)
                    if doc is None or doc.disposition is not None:
                        continue
                    record_triage(conn, doc, p.disposition, actor=actor, reason=p.reason)
                    applied += 1
        return {
            "site": name,
            "proposals": [dataclasses.asdict(p) for p in proposals],
            "applied": applied if apply else 0,
        }

    def advance_document(
        self,
        doc_id: int,
        to_status: str,
        *,
        reason: str | None = None,
        actor: str | None = None,
        authorized_by: str | None = None,
    ) -> dict[str, Any]:
        """Manual lifecycle transition. Scanner-only states are rejected here --
        they are entered by sync/recheck evidence, never by claim."""
        from pdfscan.lifecycle import TransitionError, advance
        from pdfscan.models import DocStatus

        actor = actor or self._default_actor()
        try:
            to = DocStatus(to_status)
        except ValueError as exc:
            valid = ", ".join(s.value for s in DocStatus)
            raise ScannerError(f"unknown status '{to_status}' (one of: {valid})") from exc
        with session(self.settings.db_path) as conn:
            doc = DocumentRepository(conn).get(doc_id)
            if doc is None:
                raise ScannerError(f"No document #{doc_id}")
            try:
                advance(conn, doc, to, actor=actor, reason=reason, authorized_by=authorized_by)
            except TransitionError as exc:
                raise ScannerError(str(exc)) from exc
        return {"id": doc_id, "status": to.value}

    def document_board(self, name: str | None = None) -> dict[str, Any]:
        """Status-column counts -- the project-management overview."""
        site = self._require_site(name) if name else None
        with session(self.settings.db_path) as conn:
            counts = DocumentRepository(conn).status_counts(site.id if site else None)
        return {"site": name, "columns": counts, "total": sum(counts.values())}

    # -- work queue (worker + QA surface) -----------------------------------------
    def _playbooks(self) -> dict[str, list[str]]:
        from pdfscan.config import load_playbooks

        return load_playbooks(self.settings.resolve_path("config/playbooks.yaml"))

    def claim_next(self, assignee: str, name: str | None = None) -> dict[str, Any] | None:
        """Claim the highest-priority queued document for ``assignee``: assign,
        move to in_progress, instantiate its playbook checklist, return the
        task card. Returns None when the queue is empty."""
        from pdfscan.lifecycle import advance
        from pdfscan.models import DocStatus

        queue = self.list_documents(name, status="queued")
        pick = next(
            (d for d in queue if d["assignee"] in (None, assignee)),
            None,
        )
        if pick is None:
            return None
        actor = f"human:{assignee}"
        with session(self.settings.db_path) as conn:
            repo = DocumentRepository(conn)
            doc = repo.get(pick["id"])
            repo.set_fields(doc.id, assignee_email=assignee, worked_by=assignee)
            advance(conn, doc, DocStatus.in_progress, actor=actor, reason="claimed")
            prompts = self._playbooks().get(doc.playbook or "standard")
            if prompts is None:
                prompts = self._playbooks()["standard"]
            ChecklistRepository(conn).instantiate(doc.id, prompts)
        return self.task_card(pick["id"])

    def task_card(self, doc_id: int) -> dict[str, Any]:
        """Everything a worker needs: document card + saved-copy path +
        checklist with the acceptance gate."""
        card = self.show_document(doc_id)
        with session(self.settings.db_path) as conn:
            checks = ChecklistRepository(conn)
            card["checklist"] = checks.list_for(doc_id)
            card["gate"] = checks.gate(doc_id)
        return card

    def answer_checklist(
        self, doc_id: int, step_no: int, answer: str, *, by: str
    ) -> dict[str, Any]:
        """Record one checklist answer. When the gate completes and the machine
        check already passed, the document moves on to QA."""
        from pdfscan.lifecycle import advance
        from pdfscan.models import DocStatus

        with session(self.settings.db_path) as conn:
            checks = ChecklistRepository(conn)
            try:
                if not checks.answer(doc_id, step_no, answer, by):
                    raise ScannerError(f"No checklist step {step_no} on document #{doc_id}")
            except ValueError as exc:
                raise ScannerError(str(exc)) from exc
            EventRepository(conn).add(
                "document", doc_id, "checklist", f"human:{by}",
                detail={"step": step_no, "answer": answer},
            )
            gate = checks.gate(doc_id)
            doc = DocumentRepository(conn).get(doc_id)
            if gate["complete"] and doc.status is DocStatus.auto_check_passed:
                advance(conn, doc, DocStatus.qa_review, actor=f"human:{by}",
                        reason="checklist complete")
            return {"gate": gate, "status": doc.status.value}

    def verify_task_file(
        self, doc_id: int, file_path: str | Path, *, by: str
    ) -> dict[str, Any]:
        """Machine gate for a worker's edited file: veraPDF + analysis + the
        remediation classifier must say good_to_go. On pass: store the report
        (hash-keyed, so the future live crawl reuses it), remember the
        remediated hash for recheck, and advance. On fail: report why."""
        from pdfscan.classify import Label, classify_pdf
        from pdfscan.lifecycle import advance
        from pdfscan.models import DocStatus
        from pdfscan.pdf.verify import verify_file

        path = Path(file_path)
        if not path.exists():
            raise ScannerError(f"No such file: {path}")
        cmd = self._verapdf_cmd()
        ignore = self._ignore_profiles()
        profile = self._classification_profile()
        file_hash, vera, rules, analysis, row = verify_file(path, self.settings, cmd, ignore)
        counted = [r for r in rules if not ignore.is_ignored(r.clause, r.test_number)]
        cls = classify_pdf(row, counted, profile)
        actor = f"human:{by}"

        with session(self.settings.db_path) as conn:
            doc = DocumentRepository(conn).get(doc_id)
            if doc is None:
                raise ScannerError(f"No document #{doc_id}")
            reports = ReportRepository(conn)
            from pdfscan.models import PdfReport

            reports.upsert(
                PdfReport(
                    pdf_hash=file_hash,
                    violations=vera.violations,
                    failed_checks=vera.failed_checks,
                    tagged=vera.tagged,
                    image_only=vera.image_only,
                    text_type=row["text_type"],
                    title_set=row["title_set"],
                    language_set=row["language_set"],
                    page_count=row["page_count"],
                    has_form=row["has_form"],
                    complex_graphic=row["complex_graphic"],
                    has_table=row["has_table"],
                )
            )
            reports.replace_rules(file_hash, rules)
            passed = cls.label is Label.good_to_go
            EventRepository(conn).add(
                "document", doc_id, "task_verify", actor,
                detail={
                    "file": str(path), "hash": file_hash, "passed": passed,
                    "label": cls.label.value, "reason": cls.reason,
                    "violations": vera.violations,
                },
            )
            result: dict[str, Any] = {
                "passed": passed,
                "label": cls.label.value,
                "reason": cls.reason,
                "violations": vera.violations,
                "hash": file_hash,
                "status": doc.status.value,
            }
            if not passed:
                return result
            DocumentRepository(conn).set_fields(doc_id, remediated_hash=file_hash)
            if doc.status is DocStatus.in_progress:
                advance(conn, doc, DocStatus.auto_check_passed, actor=actor,
                        reason="veraPDF + classifier pass")
                if ChecklistRepository(conn).gate(doc_id)["complete"]:
                    advance(conn, doc, DocStatus.qa_review, actor=actor,
                            reason="checklist already complete")
            result["status"] = doc.status.value
            return result

    def block_task(self, doc_id: int, *, reason: str, by: str) -> dict[str, Any]:
        """Worker can't proceed: return the document to the queue with a reason
        (it lands back in the architect's view)."""
        from pdfscan.lifecycle import TransitionError, advance
        from pdfscan.models import DocStatus

        with session(self.settings.db_path) as conn:
            doc = DocumentRepository(conn).get(doc_id)
            if doc is None:
                raise ScannerError(f"No document #{doc_id}")
            try:
                advance(conn, doc, DocStatus.queued, actor=f"human:{by}",
                        reason=f"blocked: {reason}")
            except TransitionError as exc:
                raise ScannerError(str(exc)) from exc
        return {"id": doc_id, "status": "queued", "reason": reason}

    def qa_next(self, reviewer: str, name: str | None = None) -> dict[str, Any] | None:
        """Highest-priority document awaiting QA that ``reviewer`` did NOT work
        on (four-eyes rule). None if nothing is reviewable."""
        for d in self.list_documents(name, status="qa_review"):
            card = self.task_card(d["id"])
            if card.get("worked_by") != reviewer:
                return card
        return None

    def qa_review(
        self, doc_id: int, *, reviewer: str, passed: bool, reason: str | None = None
    ) -> dict[str, Any]:
        """QA verdict. Pass -> remediated (artifact approved; republish next).
        Fail -> back to in_progress with the reason on record."""
        from pdfscan.lifecycle import TransitionError, advance
        from pdfscan.models import DocStatus

        actor = f"human:{reviewer}"
        with session(self.settings.db_path) as conn:
            repo = DocumentRepository(conn)
            doc = repo.get(doc_id)
            if doc is None:
                raise ScannerError(f"No document #{doc_id}")
            if passed and doc.worked_by and doc.worked_by.lower() == reviewer.lower():
                raise ScannerError(
                    f"QA reviewer must differ from the worker ({doc.worked_by})"
                )
            try:
                if passed:
                    repo.set_fields(doc_id, qa_by=reviewer)
                    advance(conn, doc, DocStatus.remediated, actor=actor,
                            reason=reason or "QA pass")
                else:
                    advance(conn, doc, DocStatus.in_progress, actor=actor,
                            reason=f"QA fail: {reason or 'unspecified'}")
            except TransitionError as exc:
                raise ScannerError(str(exc)) from exc
        return {"id": doc_id, "status": doc.status.value}

    def recheck(self, name: str) -> dict[str, int]:
        """The closed-loop verifier: confirm removals via HTTP and confirm
        republished/replaced files by downloading and re-verifying the live URL.
        This is the only path into confirmed_live / confirmed_removed."""
        from pdfscan.lifecycle.recheck import recheck_site

        site = self._require_site(name)
        with session(self.settings.db_path) as conn:
            return recheck_site(conn, site, self.settings, self._verapdf_cmd)

    # -- outreach (owner-chasing CRM; log-only, no SMTP) ---------------------------
    def _outreach_templates(self) -> dict[str, dict[str, str]]:
        from pdfscan.config import load_outreach_templates

        return load_outreach_templates(
            self.settings.resolve_path("config/outreach_templates.yaml")
        )

    def outreach_draft(
        self,
        template: str,
        *,
        owner: str | None = None,
        person: str | None = None,
        site: str | None = None,
        doc_ids: list[int] | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Open a thread and render a draft message to a document owner.

        Recipient resolution: ``person`` (email) directly; else ``owner`` (key)
        -> its first member; else ``site`` -> the site's owner org. Drafting
        never sends -- `outreach send` is the explicitly human step.
        """
        from pdfscan.config import render_template

        templates = self._outreach_templates()
        if template not in templates:
            raise ScannerError(
                f"unknown template '{template}' (one of: {', '.join(sorted(templates))})"
            )
        actor = actor or self._default_actor()
        policy = self._policy()

        with session(self.settings.db_path) as conn:
            site_row = SiteRepository(conn).get_by_name(site) if site else None
            if site and not site_row:
                raise ScannerError(f"No such site '{site}'")
            owners = SiteOwnerRepository(conn)
            people = PersonRepository(conn)

            owner_row = None
            person_row = None
            if person:
                person_row = people.get_by_email(person)
                if person_row is None:
                    raise ScannerError(f"No person with email '{person}'")
            if owner:
                owner_row = owners.get_by_key(owner)
                if owner_row is None:
                    raise ScannerError(f"No such owner '{owner}'")
            if owner_row is None and site_row is not None and site_row.owner_id:
                owner_row = owners.get_by_id(site_row.owner_id)
            if person_row is None and owner_row is not None:
                members = people.members_of(owner_row.id)
                non_managers = [m for m in members if not m.is_manager]
                person_row = (non_managers or members or [None])[0]
            if person_row is None and owner_row is None:
                raise ScannerError("no recipient: pass --person, --owner, or a site with an owner")

            docs_repo = DocumentRepository(conn)
            docs = [d for d in (docs_repo.get(i) for i in (doc_ids or [])) if d is not None]
            if doc_ids and len(docs) != len(doc_ids):
                missing = set(doc_ids) - {d.id for d in docs}
                raise ScannerError(f"no document(s): {sorted(missing)}")

            fields = {
                "site": site or (site_row.name if site_row else ""),
                "recipient_name": (
                    person_row.full_name if person_row
                    else (owner_row.label or owner_row.key)
                ),
                "pdf_count": len(docs),
                "pdf_list": "\n".join(f"  - {d.pdf_url}" for d in docs),
                "deadline": policy.compliance_date.isoformat(),
                "sender": actor.split(":", 1)[-1],
            }
            rendered = render_template(templates[template], fields)

            repo = OutreachRepository(conn)
            thread_id = repo.create_thread(
                rendered["subject"],
                site_id=site_row.id if site_row else None,
                owner_id=owner_row.id if owner_row else None,
                person_id=person_row.id if person_row else None,
            )
            message_id = repo.add_message(
                thread_id,
                direction="out",
                recipient=person_row.email if person_row and person_row.email else None,
                template=template,
                body=rendered["body"],
            )
            if docs:
                repo.link_documents(thread_id, [d.id for d in docs])
            EventRepository(conn).add(
                "outreach", thread_id, "draft", actor,
                detail={"template": template, "message_id": message_id,
                        "recipient": fields["recipient_name"], "docs": [d.id for d in docs]},
            )
        return {
            "thread_id": thread_id,
            "message_id": message_id,
            "recipient": fields["recipient_name"],
            "recipient_email": person_row.email if person_row else None,
            "subject": rendered["subject"],
            "body": rendered["body"],
        }

    def outreach_send(self, message_id: int, *, actor: str | None = None) -> dict[str, Any]:
        """Mark a draft as sent (log-only -- the human sends the actual email)
        and start the follow-up clock."""
        from datetime import date, timedelta

        actor = actor or self._default_actor()
        policy = self._policy()
        respond_by = (date.today() + timedelta(days=policy.outreach_follow_up_days)).isoformat()
        with session(self.settings.db_path) as conn:
            repo = OutreachRepository(conn)
            msg = repo.get_message(message_id)
            if msg is None:
                raise ScannerError(f"No message #{message_id}")
            if msg["status"] != "draft":
                raise ScannerError(f"Message #{message_id} is '{msg['status']}', not a draft")
            repo.mark_sent(message_id, respond_by)
            repo.update_thread(msg["thread_id"], next_action_at=respond_by)
            EventRepository(conn).add(
                "outreach", msg["thread_id"], "sent", actor,
                detail={"message_id": message_id, "respond_by": respond_by},
            )
        return {"message_id": message_id, "thread_id": msg["thread_id"], "respond_by": respond_by}

    def outreach_log(
        self,
        thread_id: int,
        note: str,
        *,
        next_days: int | None = None,
        close: bool = False,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Record an inbound response (email reply, phone call, hallway chat)."""
        from datetime import date, timedelta

        actor = actor or self._default_actor()
        with session(self.settings.db_path) as conn:
            repo = OutreachRepository(conn)
            if repo.get_thread(thread_id) is None:
                raise ScannerError(f"No thread #{thread_id}")
            repo.add_message(thread_id, direction="in", body=note, status="received")
            status = "closed" if close else "responded"
            next_at = (
                (date.today() + timedelta(days=next_days)).isoformat()
                if next_days is not None and not close
                else None
            )
            repo.update_thread(thread_id, status=status, next_action_at=next_at)
            EventRepository(conn).add(
                "outreach", thread_id, "logged_response", actor,
                detail={"note": note[:500], "status": status, "next_action_at": next_at},
            )
        return {"thread_id": thread_id, "status": status, "next_action_at": next_at}

    def outreach_due(self, *, today: str | None = None) -> list[dict[str, Any]]:
        """The chase list: open threads whose next_action_at has arrived."""
        from datetime import date

        due_by = today or date.today().isoformat()
        with session(self.settings.db_path) as conn:
            repo = OutreachRepository(conn)
            threads = repo.list_threads(due_by=due_by)
            return [self._thread_summary(conn, t) for t in threads]

    def _thread_summary(self, conn, t: dict) -> dict[str, Any]:
        site = SiteRepository(conn).get_by_id(t["site_id"]) if t["site_id"] else None
        owner = SiteOwnerRepository(conn).get_by_id(t["owner_id"]) if t["owner_id"] else None
        person = PersonRepository(conn).get_by_id(t["person_id"]) if t["person_id"] else None
        repo = OutreachRepository(conn)
        return {
            **t,
            "site": site.name if site else None,
            "owner": owner.key if owner else None,
            "person": person.full_name if person else None,
            "person_email": person.email if person else None,
            "doc_count": len(repo.documents_for(t["id"])),
            "message_count": len(repo.messages_for(t["id"])),
        }

    def outreach_list(
        self, *, site: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        site_row = self._require_site(site) if site else None
        with session(self.settings.db_path) as conn:
            threads = OutreachRepository(conn).list_threads(
                site_id=site_row.id if site_row else None, status=status
            )
            return [self._thread_summary(conn, t) for t in threads]

    def outreach_show(self, thread_id: int) -> dict[str, Any]:
        with session(self.settings.db_path) as conn:
            repo = OutreachRepository(conn)
            t = repo.get_thread(thread_id)
            if t is None:
                raise ScannerError(f"No thread #{thread_id}")
            summary = self._thread_summary(conn, t)
            summary["messages"] = repo.messages_for(thread_id)
            summary["documents"] = repo.documents_for(thread_id)
            summary["events"] = EventRepository(conn).list_for("outreach", thread_id)
        return summary

    def outreach_escalate(self, thread_id: int, *, actor: str | None = None) -> dict[str, Any]:
        """Move a silent thread up the ladder: re-address to a manager in the
        owner org and stage an escalation draft."""
        actor = actor or self._default_actor()
        with session(self.settings.db_path) as conn:
            repo = OutreachRepository(conn)
            t = repo.get_thread(thread_id)
            if t is None:
                raise ScannerError(f"No thread #{thread_id}")
            if not t["owner_id"]:
                raise ScannerError(
                    f"Thread #{thread_id} has no owner org to escalate within"
                )
            people = PersonRepository(conn)
            managers = [
                m for m in people.members_of(t["owner_id"])
                if m.is_manager and m.id != t["person_id"]
            ]
            if not managers:
                raise ScannerError(
                    "No (other) manager in the owner org -- add one or escalate manually"
                )
            manager = managers[0]
            level = int(t["escalation_level"]) + 1
            repo.update_thread(
                thread_id, status="escalated", escalation_level=level, person_id=manager.id
            )
            EventRepository(conn).add(
                "outreach", thread_id, "escalated", actor,
                detail={"level": level, "to": manager.email or manager.full_name},
            )
            doc_ids = repo.documents_for(thread_id)
        # Stage the escalation draft as a message on the SAME thread.
        from pdfscan.config import render_template

        policy = self._policy()
        with session(self.settings.db_path) as conn:
            docs_repo = DocumentRepository(conn)
            docs = [d for d in (docs_repo.get(i) for i in doc_ids) if d]
            site = SiteRepository(conn).get_by_id(t["site_id"]) if t["site_id"] else None
            fields = {
                "site": site.name if site else "",
                "recipient_name": manager.full_name,
                "pdf_count": len(docs),
                "pdf_list": "\n".join(f"  - {d.pdf_url}" for d in docs),
                "deadline": policy.compliance_date.isoformat(),
                "sender": (actor or "").split(":", 1)[-1],
            }
            rendered = render_template(self._outreach_templates()["escalation"], fields)
            message_id = OutreachRepository(conn).add_message(
                thread_id, direction="out", recipient=manager.email,
                template="escalation", body=rendered["body"],
            )
        return {
            "thread_id": thread_id,
            "message_id": message_id,
            "escalation_level": level,
            "recipient": manager.full_name,
            "recipient_email": manager.email,
            "subject": rendered["subject"],
            "body": rendered["body"],
        }

    # -- two-phase agent actions (approval gate) ---------------------------------------
    # Whitelisted executors: an approval can only ever run one of these. The agent
    # stages the request; a human approves; execution runs under the HUMAN's
    # identity with the agent chain preserved in the approval row + events.
    _APPROVAL_ACTIONS = ("send_outreach", "apply_auto_triage")

    def request_approval(
        self, action_type: str, payload: dict, *, requested_by: str
    ) -> dict[str, Any]:
        """Stage an outward/destructive action for human sign-off."""
        if action_type not in self._APPROVAL_ACTIONS:
            raise ScannerError(
                f"unknown approval action '{action_type}' "
                f"(one of: {', '.join(self._APPROVAL_ACTIONS)})"
            )
        with session(self.settings.db_path) as conn:
            approval_id = ApprovalRepository(conn).create(action_type, payload, requested_by)
            EventRepository(conn).add(
                "approval", approval_id, "requested", requested_by,
                detail={"action_type": action_type, "payload": payload},
            )
        return {
            "approval_id": approval_id,
            "action_type": action_type,
            "status": "pending",
            "note": "staged for human approval: pdfscan approvals approve "
                    f"{approval_id}",
        }

    def list_approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        with session(self.settings.db_path) as conn:
            return ApprovalRepository(conn).list(status)

    def resolve_approval(
        self,
        approval_id: int,
        *,
        approve: bool,
        resolved_by: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Human verdict on a staged action. Approve executes it (under the
        approver's identity); reject only records the decision. A row can be
        resolved exactly once."""
        resolver = resolved_by or self._default_actor().split(":", 1)[-1]
        with session(self.settings.db_path) as conn:
            repo = ApprovalRepository(conn)
            rec = repo.get(approval_id)
            if rec is None:
                raise ScannerError(f"No approval #{approval_id}")
            status = "approved" if approve else "rejected"
            if not repo.resolve(approval_id, status, resolver, note):
                raise ScannerError(
                    f"Approval #{approval_id} is already '{rec['status']}'"
                )
            EventRepository(conn).add(
                "approval", approval_id, status, f"human:{resolver}",
                detail={"note": note, "requested_by": rec["requested_by"]},
            )
        result: dict[str, Any] = {"approval_id": approval_id, "status": status}
        if approve:
            result["executed"] = self._execute_approved(rec, resolver)
        return result

    def _execute_approved(self, rec: dict, resolver: str) -> dict[str, Any]:
        actor = f"human:{resolver}"
        payload = rec["payload"]
        if rec["action_type"] == "send_outreach":
            return self.outreach_send(int(payload["message_id"]), actor=actor)
        if rec["action_type"] == "apply_auto_triage":
            return self.auto_triage(str(payload["site"]), apply=True, actor=actor)
        raise ScannerError(f"no executor for '{rec['action_type']}'")  # unreachable

    # -- vendor routing --------------------------------------------------------------
    def vendor_bundle(self, name: str, out_dir: str | Path) -> dict[str, Any]:
        """Copy the saved files of vendor-routed, still-open documents into a
        folder with a manifest.csv -- the package you hand to a remediation
        vendor."""
        import csv

        from pdfscan.exporters.bundle import _unique_name
        from pdfscan.models import DocStatus
        from pdfscan.storage.layout import _url_parts

        site = self._require_site(name)
        open_states = {DocStatus.queued, DocStatus.in_progress}
        with session(self.settings.db_path) as conn:
            docs = [
                d for d in DocumentRepository(conn).list(site_id=site.id)
                if d.route == "vendor" and d.status in open_states
            ]
            rows = self._document_rows(conn, site.id)

        dest = Path(out_dir)
        copied, skipped = [], []
        used: set[str] = set()
        for d in docs:
            row = rows.get((site.name, d.pdf_url), {})
            src = row.get("local_path")
            if not src or not Path(src).exists():
                skipped.append(d.pdf_url)
                continue
            _sub, filename = _url_parts(d.pdf_url, row.get("file_hash") or "")
            fname = _unique_name(filename, row.get("file_hash"), used)
            used.add(fname.lower())
            dest.mkdir(parents=True, exist_ok=True)
            import shutil

            shutil.copy2(src, dest / fname)
            copied.append(
                {
                    "doc_id": d.id, "file": fname, "pdf_url": d.pdf_url,
                    "playbook": d.playbook or "standard",
                    "violations": row.get("violations"),
                    "page_count": row.get("page_count"),
                }
            )
        if copied:
            with open(dest / "manifest.csv", "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(copied[0].keys()))
                writer.writeheader()
                writer.writerows(copied)
        return {
            "site": name, "out": str(dest), "copied": len(copied),
            "skipped_no_file": skipped,
        }

    def failures(self, name: str | None = None) -> dict[str, Any]:
        """Structured failure diagnostics for one site (``name``) or all sites.

        Returns aggregate counts (by kind, by HTTP status, and -- in all-sites
        mode -- by site) plus the parsed failure list, so the CLI/MCP/Skill can
        print a diagnostic without re-deriving the ``error_message`` format. The
        crawl-level rows (e.g. ``crawl <url>: HTTP 403``) are exactly what a
        hosting team needs to see why a scan turned up empty.
        """
        from collections import Counter

        with session(self.settings.db_path) as conn:
            frepo = FailureRepository(conn)
            srepo = SiteRepository(conn)
            if name is not None:
                site = srepo.get_by_name(name)
                if not site:
                    raise ScannerError(f"No such site '{name}'")
                raw = frepo.list_by_site(site.id)
                site_names = {site.id: site.name}
            else:
                raw = frepo.list_all()
                site_names = {s.id: s.name for s in srepo.list()}

        items: list[dict[str, Any]] = []
        for f in raw:
            info = classify_failure(f.error_message)
            items.append(
                {
                    "id": f.id,
                    "site": site_names.get(f.site_id, "?"),
                    "kind": info["kind"],
                    "url": info["url"],
                    "http_status": info["http_status"],
                    "detail": info["detail"],
                    "created_at": f.created_at,
                }
            )

        by_status = Counter(i["http_status"] for i in items if i["http_status"] is not None)
        return {
            "scope": name,
            "total": len(items),
            "by_kind": dict(Counter(i["kind"] for i in items)),
            "by_status": {str(k): v for k, v in sorted(by_status.items())},
            "by_site": dict(Counter(i["site"] for i in items)),
            "failures": items,
        }

    def pdf_rules(self, name: str, url: str, *, limit: int = 5) -> dict[str, Any]:
        """Per-PDF veraPDF rule breakdown for PDFs whose URL contains ``url``.

        Each rule is annotated with the current ignore policy ("ignored" /
        "counts" / a flag), so an agent can see *why* a PDF fails and which
        clauses count toward its violations -- without re-running veraPDF.
        """
        ignore = self._ignore_profiles()
        with session(self.settings.db_path) as conn:
            site = SiteRepository(conn).get_by_name(name)
            if not site:
                raise ScannerError(f"No such site '{name}'")
            pdfs = PdfRepository(conn)
            reports = ReportRepository(conn)
            matches = [
                p for p in pdfs.list_by_site(site.id) if url.lower() in p.pdf_url.lower()
            ]
            shown = []
            for p in matches[:limit]:
                rules = reports.list_rules(p.file_hash) if p.file_hash else []
                counted = 0
                detail = []
                for r in rules:
                    ignored = ignore.is_ignored(r.clause, r.test_number)
                    flag = ignore.flag_for(r.clause, r.test_number)
                    if not ignored:
                        counted += 1
                    detail.append(
                        {
                            "clause": r.clause,
                            "test": r.test_number,
                            "failed_checks": r.failed_checks,
                            "policy": "ignored" if ignored else (flag or "counts"),
                            "description": r.description,
                        }
                    )
                shown.append(
                    {
                        "pdf_url": p.pdf_url,
                        "file_hash": p.file_hash,
                        "verified": bool(p.file_hash),
                        "counted_violations": counted,
                        "total_rules": len(rules),
                        "rules": detail,
                    }
                )
        return {"site": name, "query": url, "matched": len(matches), "pdfs": shown}

    # -- ownership (site owners + responsible people) ---------------------------
    def add_owner(self, key: str, *, label: str | None = None, notes: str | None = None) -> int:
        with session(self.settings.db_path) as conn:
            return SiteOwnerRepository(conn).upsert(
                SiteOwner(id=None, key=key, label=label, notes=notes)
            )

    def list_owners(self) -> list[dict]:
        with session(self.settings.db_path) as conn:
            owners = SiteOwnerRepository(conn)
            people = PersonRepository(conn)
            return [
                {
                    "key": o.key,
                    "label": o.label,
                    "members": len(people.members_of(o.id)),
                    "sites": len(owners.site_names(o.id)),
                }
                for o in owners.list()
            ]

    def show_owner(self, key: str) -> dict | None:
        with session(self.settings.db_path) as conn:
            owners = SiteOwnerRepository(conn)
            owner = owners.get_by_key(key)
            if not owner:
                return None
            members = PersonRepository(conn).members_of(owner.id)
            return {
                "key": owner.key,
                "label": owner.label,
                "notes": owner.notes,
                "sites": owners.site_names(owner.id),
                "members": [
                    {
                        "employee_id": p.employee_id,
                        "name": p.full_name,
                        "email": p.email,
                        "is_manager": p.is_manager,
                    }
                    for p in members
                ],
            }

    def remove_owner(self, key: str) -> bool:
        with session(self.settings.db_path) as conn:
            return SiteOwnerRepository(conn).remove(key)

    def add_person(
        self, employee_id: str, full_name: str, *, email: str | None = None, is_manager: bool = False
    ) -> int:
        with session(self.settings.db_path) as conn:
            return PersonRepository(conn).upsert(
                Person(
                    id=None,
                    employee_id=employee_id,
                    full_name=full_name,
                    email=email,
                    is_manager=is_manager,
                )
            )

    def list_people(self) -> list[dict]:
        with session(self.settings.db_path) as conn:
            return [
                {
                    "employee_id": p.employee_id,
                    "name": p.full_name,
                    "email": p.email,
                    "is_manager": p.is_manager,
                }
                for p in PersonRepository(conn).list()
            ]

    def remove_person(self, employee_id: str) -> bool:
        with session(self.settings.db_path) as conn:
            return PersonRepository(conn).remove(employee_id)

    def _resolve_membership(self, conn, employee_id: str, owner_key: str) -> tuple[int, int]:
        person = PersonRepository(conn).get_by_employee_id(employee_id)
        owner = SiteOwnerRepository(conn).get_by_key(owner_key)
        if not person:
            raise ScannerError(f"No such person '{employee_id}'")
        if not owner:
            raise ScannerError(f"No such owner '{owner_key}'")
        return person.id, owner.id

    def assign_person(self, employee_id: str, owner_key: str) -> bool:
        with session(self.settings.db_path) as conn:
            pid, oid = self._resolve_membership(conn, employee_id, owner_key)
            return PersonRepository(conn).add_membership(pid, oid)

    def unassign_person(self, employee_id: str, owner_key: str) -> bool:
        with session(self.settings.db_path) as conn:
            pid, oid = self._resolve_membership(conn, employee_id, owner_key)
            return PersonRepository(conn).remove_membership(pid, oid)

    def set_site_owner(self, site_name: str, owner_key: str | None) -> bool:
        """Assign (or clear, with ``owner_key=None``) a site's owner org by key."""
        with session(self.settings.db_path) as conn:
            owner_id: int | None = None
            if owner_key:
                owner = SiteOwnerRepository(conn).get_by_key(owner_key)
                if not owner:
                    raise ScannerError(f"No such owner '{owner_key}'")
                owner_id = owner.id
            if not SiteRepository(conn).set_owner(site_name, owner_id):
                raise ScannerError(f"No such site '{site_name}'")
            return True

    def whois(self, site_name: str) -> dict[str, Any]:
        """Owner + responsible people for a site (who to contact)."""
        with session(self.settings.db_path) as conn:
            site = SiteRepository(conn).get_by_name(site_name)
            if not site:
                raise ScannerError(f"No such site '{site_name}'")
            owner = SiteOwnerRepository(conn).get_by_id(site.owner_id) if site.owner_id else None
            responsible = [
                {
                    "employee_id": p.employee_id,
                    "name": p.full_name,
                    "email": p.email,
                    "is_manager": p.is_manager,
                }
                for p in SiteRepository(conn).responsible_people(site.id)
            ]
            return {
                "site": site_name,
                "owner": owner.key if owner else None,
                "owner_label": owner.label if owner else None,
                "responsible": responsible,
            }

    def import_people(
        self, *, sites=None, employees=None, managers=None, assignments=None
    ) -> dict[str, Any]:
        """Bulk-load owners/people/assignments from CSULA-style CSVs (each optional)."""
        from pdfscan.people import run_import

        with session(self.settings.db_path) as conn:
            report = run_import(
                conn, sites=sites, employees=employees, managers=managers, assignments=assignments
            )
        return dataclasses.asdict(report)

    # -- calibration ------------------------------------------------------------
    def evaluate(self, path: str | Path, *, profile_path: str | None = None) -> dict[str, Any]:
        """Score the classifier against pre-sorted PDFs under ``path``.

        ``path`` holds category subfolders (good_to_go / fit_for_automated_tagging
        / needs_manual_remediation, aliases accepted). Returns the eval report as
        a JSON-friendly dict (accuracy, confusion matrix, per-class metrics,
        mismatches). ``profile_path`` overrides the classification profile so a
        candidate YAML can be scored without editing the shipped one.
        """
        from pdfscan.classify.evaluate import evaluate as _evaluate
        from pdfscan.classify.evaluate import load_labeled_set

        cmd = self._verapdf_cmd()
        ignore = self._ignore_profiles()
        if profile_path:
            from pdfscan.config import load_classification_profile

            profile = load_classification_profile(self.settings.resolve_path(profile_path))
        else:
            profile = self._classification_profile()

        labeled = load_labeled_set(path)
        if not labeled:
            raise ScannerError(
                f"no labelled PDFs under '{path}' "
                "(expected category subfolders: good_to_go/, fit_for_automated_tagging/, "
                "needs_manual_remediation/)"
            )
        report = _evaluate(labeled, self.settings, cmd, ignore, profile)
        return report.to_dict()

    # -- export -----------------------------------------------------------------
    def export(
        self,
        fmt: str,
        out: str | Path,
        *,
        name: str | None = None,
        all_sites: bool = False,
        with_files: bool = False,
    ) -> dict[str, Any]:
        if fmt not in _EXPORTERS:
            raise ScannerError(f"unknown export format '{fmt}'")
        if not all_sites and not name:
            raise ScannerError("provide a site name or set all_sites=True")
        rows = collect_rows(self.settings, None if all_sites else name)
        if fmt == "html":
            path = export_html(rows, out, with_files=with_files)
        else:
            path = _EXPORTERS[fmt](rows, out)
        return {"rows": len(rows), "path": str(path)}

    # -- veraPDF tooling --------------------------------------------------------
    def setup_verapdf(self, force: bool = False) -> str:
        from pdfscan.verapdf_dist import ensure_verapdf

        return ensure_verapdf(self.settings, force=force)

    def doctor(self) -> dict[str, Any]:
        from pdfscan.utils.tools_check import (
            java_available,
            playwright_chromium_installed,
            verapdf_available,
        )

        java_ok, java_ver = java_available()
        vera_ok, vera_ver = verapdf_available(self.settings)
        return {
            "java": {"ok": java_ok, "version": java_ver},
            "verapdf": {"ok": vera_ok, "version": vera_ver},
            "playwright_chromium": playwright_chromium_installed(),
        }

    def paths(self) -> dict[str, Any]:
        """Resolved output locations (database, exports, remediation, scratch, verapdf)."""
        return self.settings.output_paths()

    # -- easy mode --------------------------------------------------------------
    def quickstart(
        self,
        name: str,
        root: str | Path,
        *,
        label: str | None = None,
        sites: list[dict] | None = None,
        activate: bool = True,
        migrate: bool = True,
    ) -> dict[str, Any]:
        """Stand up a ready-to-use scan workspace in one call (the core of `init`).

        Registers (and by default activates) a named session at ``root``, creates
        the folder, migrates the session's database, and optionally adds ``sites``
        (each a dict with ``name`` + ``seeds`` and any extra ``add_site`` kwargs).
        This service's settings are re-pointed at the new workspace, so subsequent
        calls (e.g. :meth:`add_site`) target it. Returns a JSON-friendly summary.
        """
        from pdfscan.config import load_sessions, write_session_launcher
        from pdfscan.db import migrate as run_migrate

        registry = load_sessions()
        record = registry.add(name, root, label=label, activate=activate)
        registry.save()
        record.root.mkdir(parents=True, exist_ok=True)
        write_session_launcher(record.root)
        # Re-point this service at the session's workspace for the rest of the call.
        self.settings = load_settings(config_path=self.settings.config_path, session=record.name)
        version: int | None = None
        if migrate:
            with session(self.settings.db_path) as conn:
                version = run_migrate(conn)
        added: list[str] = []
        for spec in sites or []:
            extra = {k: v for k, v in spec.items() if k not in {"name", "seeds"}}
            self.add_site(spec["name"], spec["seeds"], **extra)
            added.append(spec["name"])
        return {
            "session": record.name,
            "root": str(record.root),
            "active": registry.active == record.name,
            "schema_version": version,
            "sites_added": added,
            "paths": self.settings.output_paths(),
        }

    # -- orchestration ----------------------------------------------------------
    def run(
        self,
        name: str,
        *,
        do_crawl: bool = True,
        do_verify: bool = True,
        do_archive: bool = True,
        do_404: bool = False,
        verify_limit: int | None = None,
        overrides: dict[str, Any] | None = None,
        exports: list[str] | None = None,
        with_files: bool = False,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {"site": name}
        if do_crawl:
            result["crawl"] = self.crawl(name, overrides)
        if do_verify:
            try:
                result["verify"] = self.verify(name, limit=verify_limit)
            except ScannerError as exc:
                result["verify"] = {"skipped": str(exc)}
        if do_archive:
            result["archived"] = self.archive(name)
        if do_404:
            result["check_404"] = self.check_404(name)
        if exports:
            export_dir = self.settings.export_dir
            export_dir.mkdir(parents=True, exist_ok=True)
            ext = {"csv": "csv", "json": "json", "excel": "xlsx", "html": "html"}
            result["exports"] = {
                fmt: self.export(
                    fmt, export_dir / f"{name}.{ext[fmt]}", name=name, with_files=with_files
                )["path"]
                for fmt in exports
            }
        return result
