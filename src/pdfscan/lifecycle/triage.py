"""Auto-triage rules and playbook selection.

``auto_proposals`` implements the encodable parts of the researched decision
trees (dead URL -> remove; archive heuristics + pre-cutoff posting -> archive
exemption). It only ever *proposes* -- the CLI shows the batch and a human
confirms, keeping judgment auditable (UW's documented failure was subjective,
inconsistent triage; ours is rules + a recorded human sign-off).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from pdfscan.config.policy import Policy
from pdfscan.models import Disposition, Document


@dataclass(frozen=True)
class TriageProposal:
    document_id: int
    pdf_url: str
    disposition: Disposition
    reason: str


def _first_seen_date(doc: Document) -> date | None:
    if not doc.first_seen_at:
        return None
    try:
        return date.fromisoformat(str(doc.first_seen_at)[:10])
    except ValueError:
        return None


def auto_proposals(
    docs: list[Document],
    row_by_url: dict[str, dict],
    policy: Policy,
) -> list[TriageProposal]:
    """Rule-based disposition proposals for untriaged documents.

    ``row_by_url`` maps pdf_url -> collapsed export row (carries pdf_404 /
    archived flags from the link graph). Documents already carrying a
    disposition are never touched.
    """
    out: list[TriageProposal] = []
    for doc in docs:
        if doc.disposition is not None or doc.id is None:
            continue
        row = row_by_url.get(doc.pdf_url, {})
        if policy.auto_dead_url_to_remove and row.get("pdf_404"):
            out.append(
                TriageProposal(
                    doc.id, doc.pdf_url, Disposition.remove,
                    "auto: URL returns 404 (dead link)",
                )
            )
            continue
        if policy.auto_archived_flag_to_archive and row.get("archived"):
            seen = _first_seen_date(doc)
            if seen is not None and seen < policy.archive_cutoff_date:
                out.append(
                    TriageProposal(
                        doc.id, doc.pdf_url, Disposition.archive_exempt,
                        f"auto: archive heuristics match and first seen {seen} "
                        f"predates cutoff {policy.archive_cutoff_date}",
                    )
                )
    return out


def pick_playbook(row: dict) -> str:
    """Choose the remediation playbook from stored analysis signals
    (AED COP: scans get a distinct OCR-first branch; forms and tables have
    their own acceptance criteria)."""
    if row.get("image_only"):
        return "scan_ocr"
    if row.get("has_form"):
        return "forms"
    if row.get("has_table"):
        return "tables"
    return "standard"
