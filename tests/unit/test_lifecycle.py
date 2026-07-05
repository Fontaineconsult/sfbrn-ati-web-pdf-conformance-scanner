"""Lifecycle machine, sync, auto-triage, and priority-scoring tests."""

from __future__ import annotations

from datetime import date

import pytest

from pdfscan.config.policy import Policy, load_policy
from pdfscan.db.repositories import (
    DocumentRepository,
    EventRepository,
    PdfRepository,
    ReportRepository,
    SiteRepository,
)
from pdfscan.lifecycle import (
    TransitionError,
    advance,
    auto_proposals,
    pick_playbook,
    priority_score,
    record_triage,
)
from pdfscan.models import (
    DiscoveredPdf,
    Disposition,
    DocStatus,
    PdfReport,
    Site,
    SiteConfig,
)

PARENT = "https://x/page"


def _site(conn, name="hr") -> int:
    return SiteRepository(conn).add(Site(id=None, name=name, config=SiteConfig(seeds=["https://x"])))


def _doc(conn, sid, url="https://x/a.pdf"):
    pdfs = PdfRepository(conn)
    pdfs.upsert(DiscoveredPdf(url, PARENT, sid))
    repo = DocumentRepository(conn)
    repo.sync_from_pdf_files(sid)
    return repo.get_by_url(sid, url)


# -- machine --------------------------------------------------------------------
def test_advance_valid_transition_writes_event(conn):
    sid = _site(conn)
    doc = _doc(conn, sid)
    advance(conn, doc, DocStatus.verified, actor="scanner", scanner_evidence=True)
    assert doc.status is DocStatus.verified
    events = EventRepository(conn).list_for("document", doc.id)
    assert len(events) == 1
    assert events[0]["action"] == "status_change"
    assert events[0]["detail"] == {"from": "discovered", "to": "verified", "reason": None}


def test_advance_invalid_transition_rejected(conn):
    sid = _site(conn)
    doc = _doc(conn, sid)
    with pytest.raises(TransitionError, match="cannot move"):
        advance(conn, doc, DocStatus.qa_review, actor="human:x")


def test_scanner_only_states_require_evidence(conn):
    sid = _site(conn)
    doc = _doc(conn, sid)
    with pytest.raises(TransitionError, match="scanner evidence"):
        advance(conn, doc, DocStatus.verified, actor="human:x")
    # the same transition with evidence succeeds
    advance(conn, doc, DocStatus.verified, actor="scanner", scanner_evidence=True)


def test_record_triage_sets_disposition_and_branch_state(conn):
    sid = _site(conn)
    doc = _doc(conn, sid)
    advance(conn, doc, DocStatus.verified, actor="scanner", scanner_evidence=True)
    new = record_triage(conn, doc, Disposition.remove, actor="human:dan", reason="dead")
    assert new is DocStatus.removal_requested
    fresh = DocumentRepository(conn).get(doc.id)
    assert fresh.disposition is Disposition.remove
    assert fresh.status is DocStatus.removal_requested
    actions = [e["action"] for e in EventRepository(conn).list_for("document", doc.id)]
    assert actions == ["status_change", "triage", "status_change"]


def test_record_triage_rejects_scanner_only_disposition(conn):
    sid = _site(conn)
    doc = _doc(conn, sid)
    with pytest.raises(TransitionError):
        record_triage(conn, doc, Disposition.already_accessible, actor="human:x")


def test_confirmed_states_unreachable_by_claim(conn):
    sid = _site(conn)
    doc = _doc(conn, sid)
    advance(conn, doc, DocStatus.verified, actor="scanner", scanner_evidence=True)
    record_triage(conn, doc, Disposition.remove, actor="human:x")
    with pytest.raises(TransitionError, match="scanner evidence"):
        advance(conn, doc, DocStatus.confirmed_removed, actor="human:x")


# -- sync (closed loop) ----------------------------------------------------------
def _settings(tmp_path):
    import copy

    from pdfscan.config.settings import DEFAULTS, Settings

    return Settings(raw=copy.deepcopy(DEFAULTS), base_dir=tmp_path)


def _verify_row(conn, sid, url, *, violations=0, tagged=True, image_only=False, h="h1"):
    pdfs = PdfRepository(conn)
    row = [r for r in pdfs.list_by_site(sid) if r.pdf_url == url][0]
    pdfs.set_verified(row.id, h, None)
    ReportRepository(conn).upsert(
        PdfReport(pdf_hash=h, violations=violations, tagged=tagged, image_only=image_only)
    )


def test_sync_creates_upgrades_and_demotes(conn, tmp_path):
    from pdfscan.lifecycle import sync_site_documents

    settings = _settings(tmp_path)
    sid = _site(conn)
    pdfs = PdfRepository(conn)
    pdfs.upsert(DiscoveredPdf("https://x/good.pdf", PARENT, sid))
    pdfs.upsert(DiscoveredPdf("https://x/bad.pdf", PARENT, sid))

    counts = sync_site_documents(conn, sid, settings)
    assert counts["created"] == 2

    _verify_row(conn, sid, "https://x/good.pdf", violations=0, tagged=True, h="hg")
    _verify_row(conn, sid, "https://x/bad.pdf", violations=9, tagged=False, h="hb")
    counts = sync_site_documents(conn, sid, settings)
    assert counts["verified"] == 2
    assert counts["compliant"] == 1  # only good.pdf classifies good_to_go

    repo = DocumentRepository(conn)
    good = repo.get_by_url(sid, "https://x/good.pdf")
    bad = repo.get_by_url(sid, "https://x/bad.pdf")
    assert good.status is DocStatus.compliant
    assert bad.status is DocStatus.verified
    assert bad.playbook == "standard"

    # regression: good.pdf replaced by an untagged file -> demoted to verified
    ReportRepository(conn).upsert(PdfReport(pdf_hash="hg", violations=5, tagged=False))
    counts = sync_site_documents(conn, sid, settings)
    assert counts["demoted"] == 1
    assert repo.get_by_url(sid, "https://x/good.pdf").status is DocStatus.verified


def test_sync_voids_archive_exemption_on_hash_drift(conn, tmp_path):
    from pdfscan.lifecycle import sync_site_documents

    settings = _settings(tmp_path)
    sid = _site(conn)
    pdfs = PdfRepository(conn)
    pdfs.upsert(DiscoveredPdf("https://x/old.pdf", PARENT, sid))
    _verify_row(conn, sid, "https://x/old.pdf", violations=3, tagged=False, h="h_orig")
    sync_site_documents(conn, sid, settings)

    repo = DocumentRepository(conn)
    doc = repo.get_by_url(sid, "https://x/old.pdf")
    record_triage(conn, doc, Disposition.archive_exempt, actor="human:dan")
    repo.set_fields(doc.id, archived_hash="h_orig", archived_at="2026-07-01")
    advance(conn, doc, DocStatus.archived, actor="human:dan")

    # the live file changes -> hash drift -> exemption voided, back to verified
    prow = [r for r in pdfs.list_by_site(sid)][0]
    pdfs.set_verified(prow.id, "h_changed", None)
    ReportRepository(conn).upsert(PdfReport(pdf_hash="h_changed", violations=3, tagged=False))
    counts = sync_site_documents(conn, sid, settings)
    assert counts["demoted"] == 1
    assert repo.get_by_url(sid, "https://x/old.pdf").status is DocStatus.verified


def test_sync_never_regresses_workflow_states(conn, tmp_path):
    from pdfscan.lifecycle import sync_site_documents

    settings = _settings(tmp_path)
    sid = _site(conn)
    pdfs = PdfRepository(conn)
    pdfs.upsert(DiscoveredPdf("https://x/wip.pdf", PARENT, sid))
    _verify_row(conn, sid, "https://x/wip.pdf", violations=4, tagged=False, h="hw")
    sync_site_documents(conn, sid, settings)

    repo = DocumentRepository(conn)
    doc = repo.get_by_url(sid, "https://x/wip.pdf")
    record_triage(conn, doc, Disposition.remediate, actor="human:dan")
    assert doc.status is DocStatus.queued

    sync_site_documents(conn, sid, settings)  # re-sync must not touch queued work
    assert repo.get_by_url(sid, "https://x/wip.pdf").status is DocStatus.queued


# -- auto-triage rules -----------------------------------------------------------
def test_auto_proposals_dead_url_and_archive(conn):
    policy = Policy(archive_cutoff_date=date(2030, 1, 1))  # first_seen is "now" < 2030
    sid = _site(conn)
    dead = _doc(conn, sid, "https://x/dead.pdf")
    arch = _doc(conn, sid, "https://x/2019/old.pdf")
    live = _doc(conn, sid, "https://x/live.pdf")
    rows = {
        "https://x/dead.pdf": {"pdf_404": 1},
        "https://x/2019/old.pdf": {"archived": 1},
        "https://x/live.pdf": {},
    }
    props = auto_proposals([dead, arch, live], rows, policy)
    by_url = {p.pdf_url: p.disposition for p in props}
    assert by_url == {
        "https://x/dead.pdf": Disposition.remove,
        "https://x/2019/old.pdf": Disposition.archive_exempt,
    }


def test_auto_proposals_archive_needs_pre_cutoff_first_seen(conn):
    policy = Policy(archive_cutoff_date=date(2020, 1, 1))  # first_seen (now) is after
    sid = _site(conn)
    arch = _doc(conn, sid, "https://x/archive/x.pdf")
    props = auto_proposals([arch], {"https://x/archive/x.pdf": {"archived": 1}}, policy)
    assert props == []


# -- playbook + priority ----------------------------------------------------------
def test_pick_playbook_routing():
    assert pick_playbook({"image_only": 1}) == "scan_ocr"
    assert pick_playbook({"has_form": 1}) == "forms"
    assert pick_playbook({"has_table": 1}) == "tables"
    assert pick_playbook({}) == "standard"
    # scans outrank forms: OCR is the mandatory precondition
    assert pick_playbook({"image_only": 1, "has_form": 1}) == "scan_ocr"


def test_priority_score_weights_and_deadline_boost():
    policy = Policy(compliance_date=date(2026, 9, 1))
    far = priority_score(
        policy=policy, references=10, violations=4, has_form=True,
        today=date(2020, 1, 1),
    )
    assert far == 10 * 1.0 + 4 * 0.5 + 20.0
    near = priority_score(
        policy=policy, references=10, violations=4, has_form=True,
        today=date(2026, 8, 1),  # inside the 180-day window
    )
    assert near == round(far * 1.5, 2)


def test_load_policy_defaults_and_overrides(tmp_path):
    assert load_policy(tmp_path / "missing.yaml").compliance_date == date(2026, 4, 24)
    p = tmp_path / "policy.yaml"
    p.write_text(
        "policy:\n  compliance_date: 2027-04-24\n"
        "priority:\n  weights: {reference: 2.0}\n"
        "auto_triage:\n  dead_url_to_remove: false\n",
        encoding="utf-8",
    )
    pol = load_policy(p)
    assert pol.compliance_date == date(2027, 4, 24)
    assert pol.priority_weights["reference"] == 2.0
    assert pol.priority_weights["has_form"] == 20.0  # unspecified keys keep defaults
    assert pol.auto_dead_url_to_remove is False
