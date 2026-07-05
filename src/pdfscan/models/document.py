"""Document: the per-unique-PDF lifecycle work item (site + pdf_url).

``pdf_files`` stores the link graph (one row per reference) and ``pdf_report``
stores machine verification facts; ``document`` carries the human workflow --
status, disposition, assignment, and archive-exemption tracking. Machine facts
and workflow state stay in separate tables by design.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DocStatus(StrEnum):
    """Lifecycle states. ``SCANNER_ONLY`` states are entered exclusively by
    scanner evidence (sync/recheck/check-404), never by a human or agent claim."""

    discovered = "discovered"
    verified = "verified"
    compliant = "compliant"  # classifier says good_to_go; terminal unless recheck regresses
    # remediate / convert / rebuild / alternative branch
    queued = "queued"
    in_progress = "in_progress"
    auto_check_passed = "auto_check_passed"
    qa_review = "qa_review"
    remediated = "remediated"
    awaiting_republish = "awaiting_republish"
    # fix_at_source branch
    sent_to_owner = "sent_to_owner"
    awaiting_replacement = "awaiting_replacement"
    # remove branch
    removal_requested = "removal_requested"
    confirmed_removed = "confirmed_removed"
    # archive-exemption branch
    archive_pending = "archive_pending"
    archived = "archived"
    # keep + accommodate (terminal, documented)
    accommodation_noted = "accommodation_noted"
    # closed-loop terminal: scanner confirmed the live file is accessible/replaced
    confirmed_live = "confirmed_live"


class Disposition(StrEnum):
    """Triage outcome: what should happen to this document (research decision tree)."""

    remediate = "remediate"
    convert_to_html = "convert_to_html"
    rebuild_form = "rebuild_form"
    fix_at_source = "fix_at_source"
    provide_alternative = "provide_alternative"
    archive_exempt = "archive_exempt"
    remove = "remove"
    keep_accommodate = "keep_accommodate"
    already_accessible = "already_accessible"


# Where each disposition sends the document when triage is recorded.
DISPOSITION_ENTRY_STATUS: dict[Disposition, DocStatus] = {
    Disposition.remediate: DocStatus.queued,
    Disposition.convert_to_html: DocStatus.queued,
    Disposition.rebuild_form: DocStatus.queued,
    Disposition.provide_alternative: DocStatus.queued,
    Disposition.fix_at_source: DocStatus.sent_to_owner,
    Disposition.remove: DocStatus.removal_requested,
    Disposition.archive_exempt: DocStatus.archive_pending,
    Disposition.keep_accommodate: DocStatus.accommodation_noted,
    Disposition.already_accessible: DocStatus.compliant,
}


@dataclass
class Document:
    id: int | None
    site_id: int
    pdf_url: str
    status: DocStatus = DocStatus.discovered
    disposition: Disposition | None = None
    disposition_reason: str | None = None
    in_active_use: bool | None = None  # None = unknown (first triage gate)
    audience: str = "public"  # public | internal (ADA Title II vs Title I track)
    critical_flag: bool = False
    first_seen_at: str | None = None  # when the scanner first discovered the URL
    http_last_modified: str | None = None  # server Last-Modified at last download
    assignee_email: str | None = None
    route: str | None = None  # in_house | vendor | owner
    effort_tier: str | None = None  # bronze | silver | gold
    due_date: str | None = None
    playbook: str | None = None  # scan_ocr | forms | tables | standard
    archive_labeled: bool = False
    archived_at: str | None = None
    archived_hash: str | None = None  # hash at archive time; drift voids the exemption
    worked_by: str | None = None  # email of the worker who did the remediation
    qa_by: str | None = None  # email of the QA reviewer (must differ from worked_by)
    remediated_hash: str | None = None  # sha256 of the QA-approved artifact
