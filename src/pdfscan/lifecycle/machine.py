"""Lifecycle state machine: the single place transitions are validated and audited.

Two hard rules, both from the design research:

1. Every transition writes an append-only ``event`` row (who, when, from, to, why).
2. ``SCANNER_ONLY`` states are entered exclusively on scanner evidence (sync,
   recheck, check-404) -- a human or agent *claiming* a file was replaced or
   removed does not advance it; the crawler confirming it does. That closed loop
   is what distinguishes this tool from a ticket system.
"""

from __future__ import annotations

import sqlite3

from pdfscan.db.repositories import DocumentRepository, EventRepository
from pdfscan.models import (
    DISPOSITION_ENTRY_STATUS,
    Disposition,
    DocStatus,
    Document,
)

S = DocStatus

# from-state -> allowed to-states. Defined for all phases up front so the machine
# never needs migrating; Phase-2+ commands simply start using the later states.
TRANSITIONS: dict[DocStatus, set[DocStatus]] = {
    S.discovered: {S.verified, S.compliant} | set(DISPOSITION_ENTRY_STATUS.values()),
    S.verified: {S.compliant} | set(DISPOSITION_ENTRY_STATUS.values()),
    # recheck may demote: a compliant file replaced by a broken one re-enters triage
    S.compliant: {S.verified},
    # remediate / convert / rebuild / alternative branch
    S.queued: {S.in_progress, S.verified},
    S.in_progress: {S.auto_check_passed, S.queued, S.verified},
    S.auto_check_passed: {S.qa_review, S.in_progress},
    S.qa_review: {S.remediated, S.in_progress},
    S.remediated: {S.awaiting_republish},
    S.awaiting_republish: {S.confirmed_live},
    # fix_at_source branch
    S.sent_to_owner: {S.awaiting_replacement, S.verified},
    S.awaiting_replacement: {S.confirmed_live, S.sent_to_owner},
    # remove branch
    S.removal_requested: {S.confirmed_removed, S.verified},
    # archive branch; hash drift voids the exemption -> back to verified
    S.archive_pending: {S.archived, S.verified},
    S.archived: {S.verified},
    # terminals that can re-open
    S.accommodation_noted: {S.verified},
    S.confirmed_live: {S.verified},
    S.confirmed_removed: {S.discovered},  # URL came back on a later crawl
}

# States only scanner evidence may enter (never `advance` from CLI/MCP callers).
SCANNER_ONLY: set[DocStatus] = {
    S.verified,
    S.compliant,
    S.confirmed_live,
    S.confirmed_removed,
}


class TransitionError(ValueError):
    pass


def advance(
    conn: sqlite3.Connection,
    doc: Document,
    to: DocStatus,
    *,
    actor: str,
    reason: str | None = None,
    authorized_by: str | None = None,
    scanner_evidence: bool = False,
) -> None:
    """Validate and apply a status transition, writing the audit event.

    ``scanner_evidence=True`` is set only by sync/recheck code paths; it is the
    sole way into ``SCANNER_ONLY`` states.
    """
    assert doc.id is not None
    if to not in TRANSITIONS.get(doc.status, set()):
        raise TransitionError(f"cannot move '{doc.pdf_url}' from {doc.status} to {to}")
    if to in SCANNER_ONLY and not scanner_evidence:
        raise TransitionError(
            f"{to} requires scanner evidence (recheck/crawl/check-404), not a manual claim"
        )
    DocumentRepository(conn).set_status(doc.id, to)
    EventRepository(conn).add(
        "document",
        doc.id,
        "status_change",
        actor,
        detail={"from": doc.status.value, "to": to.value, "reason": reason},
        authorized_by=authorized_by,
    )
    doc.status = to


def record_triage(
    conn: sqlite3.Connection,
    doc: Document,
    disposition: Disposition,
    *,
    actor: str,
    reason: str | None = None,
    authorized_by: str | None = None,
) -> DocStatus:
    """Record a triage decision: set the disposition and move the document to
    that disposition's branch-entry state. Returns the new status.

    ``already_accessible`` maps to the scanner-only ``compliant`` state, so it is
    rejected here -- sync/recheck assign it from classifier evidence.
    """
    entry = DISPOSITION_ENTRY_STATUS[disposition]
    if entry in SCANNER_ONLY:
        raise TransitionError(
            f"disposition '{disposition}' is assigned by the scanner, not by triage"
        )
    assert doc.id is not None
    DocumentRepository(conn).set_disposition(doc.id, disposition, reason)
    EventRepository(conn).add(
        "document",
        doc.id,
        "triage",
        actor,
        detail={"disposition": disposition.value, "reason": reason},
        authorized_by=authorized_by,
    )
    doc.disposition = disposition
    advance(conn, doc, entry, actor=actor, reason=f"triage: {disposition.value}",
            authorized_by=authorized_by)
    return entry
