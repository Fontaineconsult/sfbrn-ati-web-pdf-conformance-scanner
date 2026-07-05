"""Phase 3: outreach CRM (draft/send/log/due/escalate) and the vendor bundle."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from pdfscan.config import load_settings
from pdfscan.config.outreach import load_outreach_templates, render_template
from pdfscan.db import migrate, session
from pdfscan.db.repositories import DocumentRepository, PdfRepository, SiteRepository
from pdfscan.models import DiscoveredPdf
from pdfscan.service import ScannerError, ScannerService


def _svc(tmp_path) -> ScannerService:
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    return ScannerService(settings)


def _seed(svc) -> dict:
    """Site + owner org (member ann, manager mia) + two documents."""
    svc.add_site("hr", ["https://x"])
    svc.add_owner("hr-group", label="HR Content Group")
    svc.add_person("e1", "Ann Member", email="ann@x.edu")
    svc.add_person("e2", "Mia Manager", email="mia@x.edu", is_manager=True)
    svc.assign_person("e1", "hr-group")
    svc.assign_person("e2", "hr-group")
    svc.set_site_owner("hr", "hr-group")
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p", sid))
        pdfs.upsert(DiscoveredPdf("https://x/b.pdf", "https://x/p", sid))
    svc.sync_documents("hr")
    with session(svc.settings.db_path) as conn:
        docs = DocumentRepository(conn).list(site_id=sid)
    return {"sid": sid, "doc_ids": [d.id for d in docs]}


# -- templates --------------------------------------------------------------------
def test_templates_defaults_render_and_override(tmp_path):
    books = load_outreach_templates(tmp_path / "missing.yaml")
    assert set(books) >= {"replace_request", "reminder", "escalation", "removal_confirm"}
    out = render_template(
        books["replace_request"],
        {"site": "hr", "recipient_name": "Ann", "pdf_count": 2,
         "pdf_list": "  - u1\n  - u2", "deadline": "2026-04-24", "sender": "dan"},
    )
    assert "inaccessible PDFs on hr" in out["subject"]
    assert "Ann" in out["body"] and "2026-04-24" in out["body"]
    # unknown merge fields render empty, never raise
    out = render_template({"subject": "{nope}", "body": "x {gone} y"}, {})
    assert out == {"subject": "", "body": "x  y"}

    p = tmp_path / "outreach_templates.yaml"
    p.write_text(
        "templates:\n  replace_request:\n    subject: CUSTOM {site}\n    body: B\n",
        encoding="utf-8",
    )
    books = load_outreach_templates(p)
    assert books["replace_request"]["subject"] == "CUSTOM {site}"
    assert "reminder" in books  # others untouched


# -- draft ------------------------------------------------------------------------
def test_draft_resolves_recipient_via_site_owner(tmp_path):
    svc = _svc(tmp_path)
    seeded = _seed(svc)
    res = svc.outreach_draft(
        "replace_request", site="hr", doc_ids=seeded["doc_ids"]
    )
    # non-manager member preferred for the first touch
    assert res["recipient"] == "Ann Member"
    assert res["recipient_email"] == "ann@x.edu"
    assert "https://x/a.pdf" in res["body"] and "https://x/b.pdf" in res["body"]
    t = svc.outreach_show(res["thread_id"])
    assert t["documents"] == sorted(seeded["doc_ids"])
    assert t["messages"][0]["status"] == "draft"


def test_draft_person_overrides_and_validates(tmp_path):
    svc = _svc(tmp_path)
    _seed(svc)
    res = svc.outreach_draft("reminder", person="mia@x.edu", site="hr")
    assert res["recipient_email"] == "mia@x.edu"
    with pytest.raises(ScannerError, match="No person with email"):
        svc.outreach_draft("reminder", person="ghost@x.edu")
    with pytest.raises(ScannerError, match="unknown template"):
        svc.outreach_draft("nope", person="mia@x.edu")
    with pytest.raises(ScannerError, match="no recipient"):
        svc.outreach_draft("reminder")


# -- send / due / log ----------------------------------------------------------------
def test_send_starts_clock_and_due_surfaces_thread(tmp_path):
    svc = _svc(tmp_path)
    seeded = _seed(svc)
    res = svc.outreach_draft("replace_request", site="hr", doc_ids=seeded["doc_ids"])
    sent = svc.outreach_send(res["message_id"])
    expect = (date.today() + timedelta(days=14)).isoformat()
    assert sent["respond_by"] == expect

    assert svc.outreach_due() == []  # not due today
    future = (date.today() + timedelta(days=15)).isoformat()
    due = svc.outreach_due(today=future)
    assert [t["id"] for t in due] == [res["thread_id"]]
    assert due[0]["person_email"] == "ann@x.edu"

    # double-send refused
    with pytest.raises(ScannerError, match="not a draft"):
        svc.outreach_send(res["message_id"])


def test_log_response_and_close(tmp_path):
    svc = _svc(tmp_path)
    _seed(svc)
    res = svc.outreach_draft("removal_confirm", site="hr")
    svc.outreach_send(res["message_id"])
    out = svc.outreach_log(res["thread_id"], "owner will remove by Friday", next_days=7)
    assert out["status"] == "responded"
    assert out["next_action_at"] == (date.today() + timedelta(days=7)).isoformat()

    out = svc.outreach_log(res["thread_id"], "confirmed removed", close=True)
    assert out["status"] == "closed"
    far = (date.today() + timedelta(days=999)).isoformat()
    assert svc.outreach_due(today=far) == []  # closed threads never chase


# -- escalation -----------------------------------------------------------------------
def test_escalate_readdresses_to_manager_and_stages_draft(tmp_path):
    svc = _svc(tmp_path)
    seeded = _seed(svc)
    res = svc.outreach_draft("replace_request", site="hr", doc_ids=seeded["doc_ids"])
    svc.outreach_send(res["message_id"])

    esc = svc.outreach_escalate(res["thread_id"])
    assert esc["escalation_level"] == 1
    assert esc["recipient_email"] == "mia@x.edu"
    assert "As manager" in esc["body"]
    t = svc.outreach_show(res["thread_id"])
    assert t["status"] == "escalated"
    assert t["person_email"] == "mia@x.edu"
    drafts = [m for m in t["messages"] if m["status"] == "draft"]
    assert len(drafts) == 1 and drafts[0]["template"] == "escalation"

    # a second escalation has no further manager to go to
    with pytest.raises(ScannerError, match="No \\(other\\) manager"):
        svc.outreach_escalate(res["thread_id"])


# -- vendor bundle ----------------------------------------------------------------------
def test_vendor_bundle_copies_routed_docs_with_manifest(tmp_path):
    svc = _svc(tmp_path)
    seeded = _seed(svc)
    a, b = seeded["doc_ids"]
    # give doc a: a saved local file + vendor route + queued status
    saved = tmp_path / "store" / "a.pdf"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"%PDF-1.7 vendor me")
    with session(svc.settings.db_path) as conn:
        pdfs = PdfRepository(conn)
        row = [r for r in pdfs.list_by_site(seeded["sid"]) if r.pdf_url == "https://x/a.pdf"][0]
        pdfs.set_verified(row.id, "h_a", str(saved))
        from pdfscan.db.repositories import ReportRepository
        from pdfscan.models import PdfReport

        ReportRepository(conn).upsert(PdfReport(pdf_hash="h_a", violations=3, tagged=False))
    svc.sync_documents("hr")
    svc.triage_document(a, "remediate", actor="human:t")
    svc.set_document(a, route="vendor")
    svc.triage_document(b, "remediate", actor="human:t")  # in_house by default

    out = tmp_path / "bundle"
    res = svc.vendor_bundle("hr", out)
    assert res["copied"] == 1
    assert (out / "manifest.csv").exists()
    manifest = (out / "manifest.csv").read_text(encoding="utf-8")
    assert "https://x/a.pdf" in manifest and "https://x/b.pdf" not in manifest
    copied_files = {p.name for p in out.iterdir()} - {"manifest.csv"}
    assert len(copied_files) == 1


def test_vendor_bundle_empty_when_nothing_routed(tmp_path):
    svc = _svc(tmp_path)
    _seed(svc)
    res = svc.vendor_bundle("hr", tmp_path / "empty_bundle")
    assert res["copied"] == 0
    assert not (tmp_path / "empty_bundle" / "manifest.csv").exists()
