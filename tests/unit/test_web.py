"""Web UI tests: auth, dashboard, the worker/QA roundtrip over HTTP, gating."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from pdfscan.config import load_settings  # noqa: E402
from pdfscan.db import migrate, session  # noqa: E402
from pdfscan.db.repositories import (  # noqa: E402
    DocumentRepository,
    PdfRepository,
    ReportRepository,
    SiteRepository,
)
from pdfscan.models import DiscoveredPdf, PdfReport  # noqa: E402
from pdfscan.pdf.verapdf import VeraSummary  # noqa: E402
from pdfscan.service import ScannerService  # noqa: E402
from pdfscan.web import create_app  # noqa: E402

ADMIN = "dan@sfsu.edu"
WORKER = "alice@sfsu.edu"
REVIEWER = "bob@sfsu.edu"


@pytest.fixture
def rig(tmp_path):
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={
            "database": {"path": str(tmp_path / "t.db")},
            "paths": {"temp_dir": str(tmp_path / "scratch")},
            "web": {"admins": [ADMIN], "secret": "test-secret"},
        },
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    svc = ScannerService(settings)
    svc.add_site("hr", ["https://x"])
    svc.add_person("e1", "Alice Worker", email=WORKER)
    svc.add_person("e2", "Bob Reviewer", email=REVIEWER)
    with session(settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pid = pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p", sid))
        pdfs.set_verified(pid, "h_a", None)
        ReportRepository(conn).upsert(
            PdfReport(pdf_hash="h_a", violations=5, tagged=False)
        )
    svc.sync_documents("hr")
    with session(settings.db_path) as conn:
        doc = DocumentRepository(conn).get_by_url(sid, "https://x/a.pdf")
    return {"settings": settings, "svc": svc, "doc_id": doc.id, "sid": sid}


def _client(rig, email: str | None = None) -> TestClient:
    client = TestClient(create_app(rig["settings"]))
    if email:
        r = client.post("/login", data={"email": email})
        assert r.status_code in (200, 303)
    return client


# -- auth --------------------------------------------------------------------------
def test_anonymous_is_redirected_to_login(rig):
    client = TestClient(create_app(rig["settings"]), follow_redirects=False)
    r = client.get("/board")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_unknown_email_rejected_known_person_accepted(rig):
    client = TestClient(create_app(rig["settings"]))
    r = client.post("/login", data={"email": "ghost@x.edu"})
    assert "Unknown email" in r.text
    r = client.post("/login", data={"email": WORKER})
    assert "Alice Worker" in r.text  # landed on the board, logged in


def test_admin_badge_from_settings(rig):
    client = _client(rig, ADMIN)
    r = client.get("/board")
    assert "(architect)" in r.text


# -- W1 dashboard ---------------------------------------------------------------------
def test_dashboard_pages_render(rig):
    client = _client(rig, WORKER)
    assert "hr" in client.get("/board").text
    r = client.get("/docs")
    assert "https://x/a.pdf" in r.text
    r = client.get(f"/docs/{rig['doc_id']}")
    assert "Scan signals" in r.text and "History" in r.text
    assert client.get("/outreach").status_code == 200
    assert client.get("/approvals").status_code == 200


# -- W2 worker + QA roundtrip over HTTP --------------------------------------------------
def _stub_verify(monkeypatch, passed=True):
    import pdfscan.pdf.verify as verify_mod

    vera = (
        VeraSummary(0, 0, True, False) if passed else VeraSummary(7, 9, False, False)
    )
    def fake(path, settings, cmd, ignore):
        row = {
            "violations": vera.violations, "failed_checks": vera.failed_checks,
            "tagged": vera.tagged, "image_only": vera.image_only,
            "text_type": "text", "title_set": True, "language_set": True,
            "page_count": 2, "has_form": False, "complex_graphic": False,
            "has_table": False, "file_hash": "h_fixed",
        }
        return "h_fixed", vera, [], None, row

    monkeypatch.setattr(verify_mod, "verify_file", fake)
    monkeypatch.setattr(ScannerService, "_verapdf_cmd", lambda self: "verapdf")


def test_worker_and_qa_full_roundtrip(rig, monkeypatch):
    _stub_verify(monkeypatch)
    doc_id = rig["doc_id"]
    rig["svc"].triage_document(doc_id, "remediate", actor="human:test")

    alice = _client(rig, WORKER)
    r = alice.post("/work/claim")
    assert f"Task #{doc_id} is yours" in r.text

    # answer every checklist step via the web form
    card = rig["svc"].task_card(doc_id)
    for item in card["checklist"]:
        r = alice.post(
            f"/docs/{doc_id}/checklist",
            data={"step_no": item["step_no"], "answer": "yes"},
        )
    assert "Checklist complete" in r.text

    # upload the fixed file -> machine gate -> straight to qa_review
    r = alice.post(
        f"/docs/{doc_id}/upload",
        files={"file": ("fixed.pdf", b"%PDF-1.7 fixed", "application/pdf")},
    )
    assert "PASS" in r.text

    # four-eyes: alice sees nothing in QA, bob sees the doc and passes it
    assert "Nothing awaiting your review" in alice.get("/qa").text
    bob = _client(rig, REVIEWER)
    r = bob.get("/qa")
    assert "https://x/a.pdf" in r.text and "Alice Worker" not in r.text
    r = bob.post(f"/docs/{doc_id}/qa", data={"verdict": "pass"})
    assert "remediated" in r.text

    with session(rig["settings"].db_path) as conn:
        doc = DocumentRepository(conn).get(doc_id)
    assert doc.qa_by == REVIEWER and doc.worked_by == WORKER


def test_upload_failure_shows_reason_and_stays(rig, monkeypatch):
    _stub_verify(monkeypatch, passed=False)
    doc_id = rig["doc_id"]
    rig["svc"].triage_document(doc_id, "remediate", actor="human:test")
    alice = _client(rig, WORKER)
    alice.post("/work/claim")
    r = alice.post(
        f"/docs/{doc_id}/upload",
        files={"file": ("bad.pdf", b"%PDF-1.7 nope", "application/pdf")},
    )
    assert "FAIL" in r.text and "Keep working" in r.text


def test_block_returns_to_queue(rig, monkeypatch):
    doc_id = rig["doc_id"]
    rig["svc"].triage_document(doc_id, "remediate", actor="human:test")
    alice = _client(rig, WORKER)
    alice.post("/work/claim")
    r = alice.post(f"/docs/{doc_id}/block", data={"reason": "source is password-locked"})
    assert "returned to the queue" in r.text


# -- W3 gating -----------------------------------------------------------------------------
def test_worker_cannot_use_architect_actions(rig):
    alice = _client(rig, WORKER)
    r = alice.post(f"/docs/{rig['doc_id']}/triage", data={"disposition": "remove"})
    assert "needs an architect" in r.text
    with session(rig["settings"].db_path) as conn:
        assert DocumentRepository(conn).get(rig["doc_id"]).disposition is None


def test_admin_triage_and_assign_via_web(rig):
    dan = _client(rig, ADMIN)
    r = dan.post(
        f"/docs/{rig['doc_id']}/triage",
        data={"disposition": "remediate", "reason": "from the web"},
    )
    assert "triaged: remediate" in r.text
    r = dan.post(f"/docs/{rig['doc_id']}/set", data={"assignee_email": WORKER})
    assert r.status_code == 200
    with session(rig["settings"].db_path) as conn:
        doc = DocumentRepository(conn).get(rig["doc_id"])
    assert doc.assignee_email == WORKER
    # web action carries the human identity into the audit trail
    events = rig["svc"].show_document(rig["doc_id"])["events"]
    assert any(e["actor"] == f"human:{ADMIN}" and e["action"] == "triage" for e in events)


def test_approval_flow_via_web(rig):
    svc = rig["svc"]
    svc.add_owner("grp", label="G")
    svc.assign_person("e1", "grp")
    svc.set_site_owner("hr", "grp")
    draft = svc.outreach_draft("reminder", site="hr")
    staged = svc.request_approval(
        "send_outreach", {"message_id": draft["message_id"]}, requested_by="agent:test"
    )
    dan = _client(rig, ADMIN)
    r = dan.get("/approvals")
    assert "send_outreach" in r.text
    r = dan.post(f"/approvals/{staged['approval_id']}", data={"verdict": "approve"})
    assert "approved" in r.text
    assert svc.outreach_show(draft["thread_id"])["messages"][0]["status"] == "sent"


def test_scanner_only_state_rejected_via_web(rig):
    dan = _client(rig, ADMIN)
    r = dan.post(
        f"/docs/{rig['doc_id']}/advance", data={"to_status": "confirmed_live"}
    )
    # ScannerError surfaces as a flash, no state change
    assert "cannot move" in r.text or "scanner evidence" in r.text
