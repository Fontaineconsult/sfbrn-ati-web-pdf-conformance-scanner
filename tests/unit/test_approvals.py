"""Phase 4: the approval gate and the MCP lifecycle mirror."""

from __future__ import annotations

import pytest

from pdfscan.config import load_settings
from pdfscan.db import migrate, session
from pdfscan.db.repositories import DocumentRepository, PdfRepository, SiteRepository
from pdfscan.mcp import handlers
from pdfscan.models import DiscoveredPdf, DocStatus
from pdfscan.service import ScannerError, ScannerService


def _svc(tmp_path) -> ScannerService:
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    return ScannerService(settings)


def _seed_outreach_draft(svc) -> dict:
    svc.add_site("hr", ["https://x"])
    svc.add_owner("grp", label="Group")
    svc.add_person("e1", "Ann", email="ann@x.edu")
    svc.assign_person("e1", "grp")
    svc.set_site_owner("hr", "grp")
    return svc.outreach_draft("reminder", site="hr")


# -- facade approval gate -----------------------------------------------------------
def test_approve_executes_send_under_human_identity(tmp_path):
    svc = _svc(tmp_path)
    draft = _seed_outreach_draft(svc)
    staged = svc.request_approval(
        "send_outreach", {"message_id": draft["message_id"]}, requested_by="agent:test"
    )
    assert staged["status"] == "pending"

    # the message is still a draft until a human approves
    t = svc.outreach_show(draft["thread_id"])
    assert t["messages"][0]["status"] == "draft"

    res = svc.resolve_approval(staged["approval_id"], approve=True, resolved_by="dan")
    assert res["status"] == "approved"
    assert res["executed"]["message_id"] == draft["message_id"]
    t = svc.outreach_show(draft["thread_id"])
    assert t["messages"][0]["status"] == "sent"
    # audit chain: agent requested, human approved
    approvals = svc.list_approvals("approved")
    assert approvals[0]["requested_by"] == "agent:test"
    assert approvals[0]["resolved_by"] == "dan"


def test_reject_never_executes_and_double_resolve_refused(tmp_path):
    svc = _svc(tmp_path)
    draft = _seed_outreach_draft(svc)
    staged = svc.request_approval(
        "send_outreach", {"message_id": draft["message_id"]}, requested_by="agent:test"
    )
    res = svc.resolve_approval(
        staged["approval_id"], approve=False, resolved_by="dan", note="wrong recipient"
    )
    assert res["status"] == "rejected" and "executed" not in res
    assert svc.outreach_show(draft["thread_id"])["messages"][0]["status"] == "draft"
    with pytest.raises(ScannerError, match="already"):
        svc.resolve_approval(staged["approval_id"], approve=True)


def test_unknown_action_type_rejected(tmp_path):
    svc = _svc(tmp_path)
    with pytest.raises(ScannerError, match="unknown approval action"):
        svc.request_approval("drop_database", {}, requested_by="agent:test")


# -- MCP mirror -----------------------------------------------------------------------
@pytest.fixture
def mcp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFSCAN_DB_PATH", str(tmp_path / "mcp.db"))
    handlers.reset_state()
    yield tmp_path
    handlers.reset_state()


def _mcp_seed_docs():
    handlers.add_site("hr", ["https://x"])
    svc = handlers._service()
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p", sid))
        pdfs.upsert(DiscoveredPdf("https://x/dead.pdf", "https://x/p", sid))
        dead = [r for r in pdfs.list_by_site(sid) if "dead" in r.pdf_url][0]
        pdfs.set_404(dead.id, True, False)
    handlers.sync_documents("hr")
    return sid


def test_mcp_lifecycle_mirror_roundtrip(mcp_db):
    _mcp_seed_docs()
    docs = handlers.list_documents("hr", needs_triage=True)
    assert docs["total"] == 2

    doc_id = docs["documents"][0]["id"]
    res = handlers.triage_document(doc_id, "remediate", reason="via MCP")
    assert res["status"] == "queued"
    card = handlers.show_document(doc_id)
    # audit trail carries the agent identity
    assert any(e["actor"] == "agent:mcp" for e in card["events"])

    claimed = handlers.claim_next_task("alice@x.edu")
    assert claimed["id"] == doc_id and claimed["status"] == "in_progress"
    gate = handlers.answer_checklist(doc_id, 1, "yes", "alice@x.edu")
    assert gate["gate"]["total"] > 0

    board = handlers.document_board("hr")
    assert board["columns"].get("in_progress") == 1


def test_mcp_advance_refuses_scanner_only(mcp_db):
    _mcp_seed_docs()
    doc_id = handlers.list_documents("hr")["documents"][0]["id"]
    res = handlers.advance_document(doc_id, "confirmed_live")
    assert res["error_type"] == "ScannerError"
    assert "scanner evidence" in res["error"] or "cannot move" in res["error"]


def test_mcp_outreach_send_is_two_phase(mcp_db):
    _mcp_seed_docs()
    handlers.add_owner("grp", "Group")
    handlers.add_person("e1", "Ann", "ann@x.edu")
    handlers.assign_person("e1", "grp")
    handlers.set_site_owner("hr", "grp")

    draft = handlers.outreach_draft("reminder", site="hr")
    assert "approval" not in draft  # drafting is free
    staged = handlers.request_outreach_send(draft["message_id"])
    assert staged["status"] == "pending"

    # not sent until a human approves
    svc = handlers._service()
    assert svc.outreach_show(draft["thread_id"])["messages"][0]["status"] == "draft"
    pending = handlers.list_approvals()
    assert pending["total"] == 1
    assert pending["approvals"][0]["requested_by"] == "agent:mcp"

    svc.resolve_approval(staged["approval_id"], approve=True, resolved_by="dan")
    assert svc.outreach_show(draft["thread_id"])["messages"][0]["status"] == "sent"
    # a second stage attempt on the now-sent message is refused
    res = handlers.request_outreach_send(draft["message_id"])
    assert res["error_type"] == "ScannerError"


def test_mcp_auto_triage_apply_is_staged_not_applied(mcp_db):
    sid = _mcp_seed_docs()
    res = handlers.auto_triage("hr", apply=True)
    assert res["staged"] is True and res["applied"] == 0
    svc = handlers._service()
    with session(svc.settings.db_path) as conn:
        dead = DocumentRepository(conn).get_by_url(sid, "https://x/dead.pdf")
    assert dead.status is DocStatus.discovered  # untouched until approval

    svc.resolve_approval(res["approval_id"], approve=True, resolved_by="dan")
    with session(svc.settings.db_path) as conn:
        dead = DocumentRepository(conn).get_by_url(sid, "https://x/dead.pdf")
    assert dead.status is DocStatus.removal_requested


def test_mcp_show_site_mirror(mcp_db):
    handlers.add_site("hr", ["https://x"], resolvers=["box"])
    res = handlers.show_site("hr")
    assert res["config"]["resolvers"] == ["box"]
    err = handlers.show_site("nope")
    assert err["error_type"] == "ScannerError"
