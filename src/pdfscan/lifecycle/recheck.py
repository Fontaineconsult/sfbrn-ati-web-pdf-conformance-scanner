"""Recheck: confirm human work against the live site (the closed loop's teeth).

The only code path into ``confirmed_removed`` and ``confirmed_live``:

- ``removal_requested``  -> HEAD the URL; a 404 confirms the removal.
- ``awaiting_republish`` -> download the live file; if it now verifies as
  good_to_go (typically because it IS the QA-approved artifact -- same hash,
  report already stored), the loop closes.
- ``sent_to_owner`` / ``awaiting_replacement`` -> a changed content hash proves
  the owner acted; re-verify decides whether it closes or still fails.

Every live verification also lands in ``pdf_files``/``pdf_report`` so ordinary
status/exports reflect the new reality without waiting for the next crawl.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable

from pdfscan.classify import Label, classify_pdf, load_classification_profile
from pdfscan.config import Settings, load_ignore_profiles
from pdfscan.db.repositories import (
    DocumentRepository,
    EventRepository,
    PdfRepository,
    ReportRepository,
)
from pdfscan.lifecycle.machine import advance
from pdfscan.models import DocStatus, PdfReport, Site
from pdfscan.utils.http import head_status

ACTOR = "scanner"

_DOWNLOAD_STATES = {
    DocStatus.awaiting_republish,
    DocStatus.awaiting_replacement,
    DocStatus.sent_to_owner,
}


def recheck_site(
    conn: sqlite3.Connection,
    site: Site,
    settings: Settings,
    verapdf_cmd_resolver: Callable[[], str],
) -> dict[str, int]:
    docs_repo = DocumentRepository(conn)
    pdfs = PdfRepository(conn)
    reports = ReportRepository(conn)
    events = EventRepository(conn)

    candidates = [
        d
        for d in docs_repo.list(site_id=site.id)
        if d.status in _DOWNLOAD_STATES or d.status is DocStatus.removal_requested
    ]
    counts = {
        "checked": 0, "confirmed_removed": 0, "confirmed_live": 0,
        "still_failing": 0, "unchanged": 0, "errors": 0,
    }
    if not candidates:
        return counts

    timeout = int(settings.get("download.timeout", 30))
    ignore = load_ignore_profiles(
        settings.resolve_path(
            settings.get("verapdf.ignore_profiles") or "config/ignore_profiles.yaml"
        )
    )
    profile = load_classification_profile(
        settings.resolve_path(
            settings.get("classification.profile") or "config/classification.yaml"
        )
    )
    verapdf_cmd: str | None = None  # resolved lazily; removals don't need it

    for doc in candidates:
        counts["checked"] += 1
        refs = [r for r in pdfs.list_by_site(site.id) if r.pdf_url == doc.pdf_url]

        if doc.status is DocStatus.removal_requested:
            status = head_status(doc.pdf_url, timeout=timeout)
            if status == 404:
                for r in refs:
                    pdfs.set_404(r.id, True, r.parent_404)
                advance(conn, doc, DocStatus.confirmed_removed, actor=ACTOR,
                        reason="HEAD returned 404", scanner_evidence=True)
                counts["confirmed_removed"] += 1
            else:
                events.add("document", doc.id, "recheck", ACTOR,
                           detail={"result": "still_up", "http_status": status})
                counts["unchanged"] += 1
            continue

        # download states: fetch the live file and re-verify it
        from pdfscan.pdf.download import download_to_file
        from pdfscan.pdf.verify import verify_file

        temp_dir = settings.temp_dir
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp = temp_dir / f"recheck_{uuid.uuid4().hex[:8]}.pdf"
        try:
            try:
                download_to_file(doc.pdf_url, temp, timeout=timeout)
                if verapdf_cmd is None:
                    verapdf_cmd = verapdf_cmd_resolver()
                file_hash, vera, rules, analysis, row = verify_file(
                    temp, settings, verapdf_cmd, ignore
                )
            except Exception as exc:
                events.add("document", doc.id, "recheck", ACTOR,
                           detail={"result": "error", "error": str(exc)})
                counts["errors"] += 1
                continue

            old_hash = refs[0].file_hash if refs else None
            if file_hash == old_hash and file_hash != doc.remediated_hash:
                # nothing changed on the live site yet
                events.add("document", doc.id, "recheck", ACTOR,
                           detail={"result": "unchanged", "hash": file_hash})
                counts["unchanged"] += 1
                continue

            # content changed (or matches the approved artifact): record reality
            if not reports.exists_for_hash(file_hash):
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
            for r in refs:
                pdfs.set_verified(r.id, file_hash, r.local_path)

            counted = [r for r in rules if not ignore.is_ignored(r.clause, r.test_number)]
            label = classify_pdf(row, counted, profile).label
            if label is Label.good_to_go:
                if doc.status is DocStatus.sent_to_owner:
                    advance(conn, doc, DocStatus.awaiting_replacement, actor=ACTOR,
                            reason="live content changed", scanner_evidence=True)
                advance(conn, doc, DocStatus.confirmed_live, actor=ACTOR,
                        reason=f"live file verifies good_to_go (hash {file_hash[:12]})",
                        scanner_evidence=True)
                counts["confirmed_live"] += 1
            else:
                events.add(
                    "document", doc.id, "recheck", ACTOR,
                    detail={
                        "result": "replaced_still_failing", "hash": file_hash,
                        "label": label.value, "violations": vera.violations,
                    },
                )
                counts["still_failing"] += 1
        finally:
            temp.unlink(missing_ok=True)

    conn.commit()
    return counts
