"""Sync document lifecycle state from scanner evidence (the closed loop).

Called after crawl and verify. This is the ONLY code path that enters the
scanner-only states: ``verified`` (a report exists), ``compliant`` (classifier
says good_to_go), and the demotions back out of them when a later scan shows
the file changed or regressed -- including voiding an archive exemption when
an "unmodified since archiving" document's content hash drifts.
"""

from __future__ import annotations

import sqlite3

from pdfscan.classify import Label, classify_rows, load_classification_profile
from pdfscan.config import Settings, load_ignore_profiles
from pdfscan.db.repositories import DocumentRepository, PdfRepository
from pdfscan.exporters import collapse_references
from pdfscan.lifecycle.machine import advance
from pdfscan.lifecycle.triage import pick_playbook
from pdfscan.models import DocStatus

ACTOR = "scanner"


def sync_site_documents(
    conn: sqlite3.Connection, site_id: int, settings: Settings
) -> dict[str, int]:
    """Upsert document rows from the link graph and apply evidence-based
    status changes. Returns counts of what happened."""
    docs_repo = DocumentRepository(conn)
    created = docs_repo.sync_from_pdf_files(site_id)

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
    references = PdfRepository(conn).export_rows(site_id)
    cls = classify_rows(conn, references, ignore, profile)
    rows = collapse_references(references)
    row_by_url = {r["pdf_url"]: r for r in rows}

    counts = {"created": created, "verified": 0, "compliant": 0, "demoted": 0}
    for doc in docs_repo.list(site_id=site_id):
        row = row_by_url.get(doc.pdf_url)
        if row is None:
            continue  # all references removed; removal is check-404/crawl's call
        has_report = row.get("violations") is not None
        label = cls[(row.get("site"), doc.pdf_url)].label

        if doc.status is DocStatus.discovered and has_report:
            advance(conn, doc, DocStatus.verified, actor=ACTOR,
                    reason="report stored", scanner_evidence=True)
            counts["verified"] += 1
        if doc.status is DocStatus.verified and doc.playbook is None and has_report:
            docs_repo.set_fields(doc.id, playbook=pick_playbook(row))  # type: ignore[arg-type]
        if doc.status is DocStatus.verified and label is Label.good_to_go:
            advance(conn, doc, DocStatus.compliant, actor=ACTOR,
                    reason="classified good_to_go", scanner_evidence=True)
            counts["compliant"] += 1
        elif doc.status is DocStatus.compliant and label is not Label.good_to_go:
            # regression: the live file changed and no longer passes
            advance(conn, doc, DocStatus.verified, actor=ACTOR,
                    reason=f"no longer good_to_go (now {label.value})", scanner_evidence=True)
            counts["demoted"] += 1
        elif (
            doc.status is DocStatus.archived
            and doc.archived_hash
            and row.get("file_hash")
            and row["file_hash"] != doc.archived_hash
        ):
            # OSU rule: any post-archival modification voids the exemption
            advance(conn, doc, DocStatus.verified, actor=ACTOR,
                    reason="content hash changed since archiving -- exemption voided",
                    scanner_evidence=True)
            counts["demoted"] += 1
    return counts
