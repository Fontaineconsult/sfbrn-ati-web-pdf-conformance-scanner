"""Phase 2: work queue, checklist gate, QA four-eyes, and the recheck closed loop.

veraPDF and the network are stubbed; the DB and lifecycle machinery are real.
"""

from __future__ import annotations

import pytest

from pdfscan.config import load_settings
from pdfscan.db import migrate, session
from pdfscan.db.repositories import (
    DocumentRepository,
    PdfRepository,
    ReportRepository,
    SiteRepository,
)
from pdfscan.models import DiscoveredPdf, DocStatus, PdfReport
from pdfscan.pdf.verapdf import VeraSummary
from pdfscan.service import ScannerError, ScannerService

GOOD = VeraSummary(violations=0, failed_checks=0, tagged=True, image_only=False)
BAD = VeraSummary(violations=7, failed_checks=9, tagged=False, image_only=False)


def _svc(tmp_path) -> ScannerService:
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    return ScannerService(settings)


def _queued_doc(svc, url="https://x/a.pdf", *, verified=True) -> int:
    """Site + one discovered PDF, triaged to remediate (status=queued)."""
    if not [s for s in svc.list_sites() if s["name"] == "hr"]:
        svc.add_site("hr", ["https://x"])
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pid = pdfs.upsert(DiscoveredPdf(url, "https://x/p", sid))
        if verified:
            h = f"h_{url[-10:]}"
            pdfs.set_verified(pid, h, None)
            ReportRepository(conn).upsert(
                PdfReport(pdf_hash=h, violations=5, tagged=False, image_only=False)
            )
    svc.sync_documents("hr")
    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get_by_url(sid, url)
    svc.triage_document(doc.id, "remediate", actor="human:test")
    return doc.id


def _fake_verify_file(row_overrides=None, vera=GOOD, file_hash="h_new"):
    def fake(path, settings, cmd, ignore):
        row = {
            "violations": vera.violations, "failed_checks": vera.failed_checks,
            "tagged": vera.tagged, "image_only": vera.image_only,
            "text_type": "text", "title_set": True, "language_set": True,
            "page_count": 3, "has_form": False, "complex_graphic": False,
            "has_table": False, "file_hash": file_hash,
        }
        row.update(row_overrides or {})
        return file_hash, vera, [], None, row

    return fake


# -- claim + checklist ------------------------------------------------------------
def test_claim_next_assigns_and_instantiates_checklist(tmp_path):
    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc)
    card = svc.claim_next("alice@x.edu")
    assert card["id"] == doc_id
    assert card["status"] == "in_progress"
    assert card["worked_by"] == "alice@x.edu"
    assert card["gate"]["total"] > 0 and not card["gate"]["complete"]
    # standard playbook was chosen (doc verified with no scan/form/table signals)
    assert card["playbook"] == "standard"


def test_claim_next_skips_docs_assigned_to_others(tmp_path):
    svc = _svc(tmp_path)
    a = _queued_doc(svc, "https://x/a.pdf")
    b = _queued_doc(svc, "https://x/b.pdf")
    svc.set_document(a, assignee_email="bob@x.edu")
    card = svc.claim_next("alice@x.edu")
    assert card["id"] == b  # a is bob's


def test_claim_next_empty_queue(tmp_path):
    svc = _svc(tmp_path)
    svc.add_site("hr", ["https://x"])
    assert svc.claim_next("alice@x.edu") is None


def test_checklist_gate_blocks_on_no(tmp_path):
    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc)
    card = svc.claim_next("alice@x.edu")
    steps = [i["step_no"] for i in card["checklist"]]
    for s in steps[:-1]:
        svc.answer_checklist(doc_id, s, "yes", by="alice@x.edu")
    res = svc.answer_checklist(doc_id, steps[-1], "no", by="alice@x.edu")
    assert res["gate"]["complete"] is False
    assert res["gate"]["blocked_by_no"] == [steps[-1]]
    res = svc.answer_checklist(doc_id, steps[-1], "yes", by="alice@x.edu")
    assert res["gate"]["complete"] is True


# -- machine gate (task verify) -----------------------------------------------------
def test_verify_task_file_pass_then_checklist_reaches_qa(tmp_path, monkeypatch):
    import pdfscan.pdf.verify as verify_mod

    monkeypatch.setattr(verify_mod, "verify_file", _fake_verify_file())
    monkeypatch.setattr(ScannerService, "_verapdf_cmd", lambda self: "verapdf")
    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc)
    card = svc.claim_next("alice@x.edu")

    f = tmp_path / "edited.pdf"
    f.write_bytes(b"%PDF-1.7 fixed")
    res = svc.verify_task_file(doc_id, f, by="alice@x.edu")
    assert res["passed"] is True
    assert res["status"] == "auto_check_passed"  # checklist not done yet

    for i in card["checklist"]:
        out = svc.answer_checklist(doc_id, i["step_no"], "yes", by="alice@x.edu")
    assert out["status"] == "qa_review"  # gate completion promoted it

    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
    assert doc.remediated_hash == "h_new"
    with session(svc.settings.db_path) as conn:
        assert ReportRepository(conn).exists_for_hash("h_new")  # report stored for reuse


def test_verify_task_file_failure_reports_why_and_stays(tmp_path, monkeypatch):
    import pdfscan.pdf.verify as verify_mod

    monkeypatch.setattr(
        verify_mod, "verify_file", _fake_verify_file(vera=BAD, file_hash="h_bad")
    )
    monkeypatch.setattr(ScannerService, "_verapdf_cmd", lambda self: "verapdf")
    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc)
    svc.claim_next("alice@x.edu")
    f = tmp_path / "edited.pdf"
    f.write_bytes(b"%PDF-1.7 nope")
    res = svc.verify_task_file(doc_id, f, by="alice@x.edu")
    assert res["passed"] is False
    assert res["status"] == "in_progress"  # no transition on failure


# -- QA -----------------------------------------------------------------------------
def _to_qa(svc, tmp_path, monkeypatch, worker="alice@x.edu") -> int:
    import pdfscan.pdf.verify as verify_mod

    monkeypatch.setattr(verify_mod, "verify_file", _fake_verify_file())
    monkeypatch.setattr(ScannerService, "_verapdf_cmd", lambda self: "verapdf")
    doc_id = _queued_doc(svc)
    card = svc.claim_next(worker)
    for i in card["checklist"]:
        svc.answer_checklist(doc_id, i["step_no"], "yes", by=worker)
    f = tmp_path / "edited.pdf"
    f.write_bytes(b"%PDF-1.7 fixed")
    svc.verify_task_file(doc_id, f, by=worker)
    return doc_id


def test_qa_four_eyes_enforced(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    doc_id = _to_qa(svc, tmp_path, monkeypatch)
    assert svc.qa_next("alice@x.edu") is None  # own work is invisible
    with pytest.raises(ScannerError, match="differ from the worker"):
        svc.qa_review(doc_id, reviewer="alice@x.edu", passed=True)
    card = svc.qa_next("bob@x.edu")
    assert card["id"] == doc_id
    res = svc.qa_review(doc_id, reviewer="bob@x.edu", passed=True)
    assert res["status"] == "remediated"
    with session(svc.settings.db_path) as conn:
        assert DocumentRepository(conn).get(doc_id).qa_by == "bob@x.edu"


def test_qa_fail_returns_to_worker(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    doc_id = _to_qa(svc, tmp_path, monkeypatch)
    res = svc.qa_review(doc_id, reviewer="bob@x.edu", passed=False, reason="alt text weak")
    assert res["status"] == "in_progress"


def test_block_returns_to_queue(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc)
    svc.claim_next("alice@x.edu")
    res = svc.block_task(doc_id, reason="password-protected source", by="alice@x.edu")
    assert res["status"] == "queued"


# -- recheck (closed loop) -----------------------------------------------------------
def test_recheck_confirms_removal_on_404(tmp_path, monkeypatch):
    from pdfscan.lifecycle import recheck as recheck_mod

    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc, "https://x/dead.pdf")
    # architect decided remove late: re-route via allowed transitions
    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
        from pdfscan.lifecycle import advance
        from pdfscan.models import DocStatus as S

        advance(conn, doc, S.verified, actor="scanner", scanner_evidence=True)
        advance(conn, doc, S.removal_requested, actor="human:test")

    monkeypatch.setattr(recheck_mod, "head_status", lambda url, timeout=30, session=None: 404)
    counts = svc.recheck("hr")
    assert counts["confirmed_removed"] == 1
    with session(svc.settings.db_path) as conn:
        assert DocumentRepository(conn).get(doc_id).status is DocStatus.confirmed_removed
        sid = SiteRepository(conn).get_by_name("hr").id
        refs = [r for r in PdfRepository(conn).list_by_site(sid) if r.pdf_url.endswith("dead.pdf")]
    assert all(r.pdf_404 for r in refs)


def test_recheck_removal_still_up_stays(tmp_path, monkeypatch):
    from pdfscan.lifecycle import recheck as recheck_mod

    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc, "https://x/alive.pdf")
    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
        from pdfscan.lifecycle import advance
        from pdfscan.models import DocStatus as S

        advance(conn, doc, S.verified, actor="scanner", scanner_evidence=True)
        advance(conn, doc, S.removal_requested, actor="human:test")
    monkeypatch.setattr(recheck_mod, "head_status", lambda url, timeout=30, session=None: 200)
    counts = svc.recheck("hr")
    assert counts["unchanged"] == 1
    with session(svc.settings.db_path) as conn:
        assert DocumentRepository(conn).get(doc_id).status is DocStatus.removal_requested


def test_recheck_confirms_live_republished_artifact(tmp_path, monkeypatch):
    """awaiting_republish -> confirmed_live when the live URL serves a passing file."""

    svc = _svc(tmp_path)
    doc_id = _to_qa(svc, tmp_path, monkeypatch)  # remediated_hash=h_new, in qa_review
    svc.qa_review(doc_id, reviewer="bob@x.edu", passed=True)
    svc.advance_document(doc_id, "awaiting_republish")

    def fake_download(url, dest, timeout=30, **kw):
        from pathlib import Path

        Path(dest).write_bytes(b"%PDF-1.7 republished")
        return dest

    monkeypatch.setattr("pdfscan.pdf.download.download_to_file", fake_download)
    monkeypatch.setattr(
        "pdfscan.pdf.verify.verify_file", _fake_verify_file(file_hash="h_new")
    )
    counts = svc.recheck("hr")
    assert counts["confirmed_live"] == 1
    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
        assert doc.status is DocStatus.confirmed_live
        sid = SiteRepository(conn).get_by_name("hr").id
        refs = [r for r in PdfRepository(conn).list_by_site(sid) if r.pdf_url == doc.pdf_url]
    assert all(r.file_hash == "h_new" for r in refs)  # live reality recorded


def test_recheck_owner_replaced_but_still_failing(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    doc_id = _queued_doc(svc, "https://x/owner.pdf")
    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
        from pdfscan.lifecycle import advance
        from pdfscan.models import DocStatus as S

        advance(conn, doc, S.verified, actor="scanner", scanner_evidence=True)
        advance(conn, doc, S.sent_to_owner, actor="human:test")

    def fake_download(url, dest, timeout=30, **kw):
        from pathlib import Path

        Path(dest).write_bytes(b"%PDF-1.7 new but bad")
        return dest

    monkeypatch.setattr("pdfscan.pdf.download.download_to_file", fake_download)
    monkeypatch.setattr(
        "pdfscan.pdf.verify.verify_file",
        _fake_verify_file(vera=BAD, file_hash="h_replaced_bad"),
    )
    monkeypatch.setattr(ScannerService, "_verapdf_cmd", lambda self: "verapdf")
    counts = svc.recheck("hr")
    assert counts["still_failing"] == 1
    with session(svc.settings.db_path) as conn:
        assert DocumentRepository(conn).get(doc_id).status is DocStatus.sent_to_owner


def test_recheck_unchanged_live_file(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    doc_id = _to_qa(svc, tmp_path, monkeypatch)
    svc.qa_review(doc_id, reviewer="bob@x.edu", passed=True)
    svc.advance_document(doc_id, "awaiting_republish")

    with session(svc.settings.db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
        sid = doc.site_id
        old_hash = [
            r.file_hash
            for r in PdfRepository(conn).list_by_site(sid)
            if r.pdf_url == doc.pdf_url
        ][0]

    def fake_download(url, dest, timeout=30, **kw):
        from pathlib import Path

        Path(dest).write_bytes(b"%PDF-1.7 same old")
        return dest

    monkeypatch.setattr("pdfscan.pdf.download.download_to_file", fake_download)
    monkeypatch.setattr(
        "pdfscan.pdf.verify.verify_file", _fake_verify_file(vera=BAD, file_hash=old_hash)
    )
    counts = svc.recheck("hr")
    assert counts["unchanged"] == 1
    with session(svc.settings.db_path) as conn:
        assert DocumentRepository(conn).get(doc_id).status is DocStatus.awaiting_republish


# -- playbooks ------------------------------------------------------------------------
def test_load_playbooks_defaults_and_override(tmp_path):
    from pdfscan.config import DEFAULT_PLAYBOOKS, load_playbooks

    books = load_playbooks(tmp_path / "missing.yaml")
    assert set(books) >= {"standard", "scan_ocr", "forms", "tables"}
    assert books["scan_ocr"][0].startswith("OCR has been run")

    p = tmp_path / "playbooks.yaml"
    p.write_text(
        "playbooks:\n  standard: [only step]\n  flyers: [check contrast]\n",
        encoding="utf-8",
    )
    books = load_playbooks(p)
    assert books["standard"] == ["only step"]
    assert books["flyers"] == ["check contrast"]
    assert books["forms"] == DEFAULT_PLAYBOOKS["forms"]  # untouched
