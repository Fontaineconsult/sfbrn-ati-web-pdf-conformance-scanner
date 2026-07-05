"""CLI tests for `pdfscan doc ...` and the `pdfscan triage` wizard."""

from __future__ import annotations

from typer.testing import CliRunner

from pdfscan.cli.app import app
from pdfscan.config import load_settings
from pdfscan.db import migrate, session
from pdfscan.db.repositories import DocumentRepository, PdfRepository, SiteRepository
from pdfscan.models import DiscoveredPdf, DocStatus
from pdfscan.service import ScannerService


def _workspace(tmp_path, monkeypatch):
    """Point the CLI at a tmp DB (via env) and seed a site with two PDFs."""
    db = tmp_path / "t.db"
    monkeypatch.setenv("PDFSCAN_DB_PATH", str(db))
    settings = load_settings(
        config_path=tmp_path / "missing.yaml", overrides={"database": {"path": str(db)}}
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    ScannerService(settings).add_site("hr", ["https://x"])
    with session(settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p1", sid))
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p2", sid))
        pdfs.upsert(DiscoveredPdf("https://x/dead.pdf", "https://x/p1", sid))
        dead = [r for r in pdfs.list_by_site(sid) if r.pdf_url == "https://x/dead.pdf"][0]
        pdfs.set_404(dead.id, True, False)
    return settings, sid


def test_doc_sync_list_set_show_roundtrip(tmp_path, monkeypatch):
    settings, sid = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()

    r = runner.invoke(app, ["doc", "sync", "hr"])
    assert r.exit_code == 0
    assert "created=2" in r.output

    r = runner.invoke(app, ["doc", "list", "hr"])
    assert r.exit_code == 0
    assert "https://x/a.pdf" in r.output

    with session(settings.db_path) as conn:
        doc = DocumentRepository(conn).get_by_url(sid, "https://x/a.pdf")

    r = runner.invoke(
        app, ["doc", "set", str(doc.id), "--assignee", "nobody@x.edu", "--tier", "bronze"]
    )
    assert r.exit_code == 0
    assert "no person with email" in r.output  # unknown assignee warns, not fails

    r = runner.invoke(app, ["doc", "show", str(doc.id)])
    assert r.exit_code == 0
    assert "nobody@x.edu" in r.output
    assert "field_change" in r.output  # audit history rendered


def test_doc_advance_refuses_scanner_only(tmp_path, monkeypatch):
    settings, sid = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    runner.invoke(app, ["doc", "sync", "hr"])
    with session(settings.db_path) as conn:
        doc = DocumentRepository(conn).get_by_url(sid, "https://x/a.pdf")
    r = runner.invoke(app, ["doc", "advance", str(doc.id), "verified"])
    assert r.exit_code == 1
    assert "scanner evidence" in r.output


def test_triage_auto_proposes_and_applies_dead_link(tmp_path, monkeypatch):
    settings, sid = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    runner.invoke(app, ["doc", "sync", "hr"])

    # decline first: nothing applied
    r = runner.invoke(app, ["triage", "hr", "--auto"], input="n\n")
    assert r.exit_code == 0
    assert "remove" in r.output and "Nothing applied" in r.output

    r = runner.invoke(app, ["triage", "hr", "--auto"], input="y\n")
    assert r.exit_code == 0
    assert "Applied 1" in r.output
    with session(settings.db_path) as conn:
        dead = DocumentRepository(conn).get_by_url(sid, "https://x/dead.pdf")
    assert dead.status is DocStatus.removal_requested


def test_triage_wizard_records_disposition(tmp_path, monkeypatch):
    settings, sid = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    runner.invoke(app, ["doc", "sync", "hr"])

    # doc list is priority-ordered; a.pdf (2 refs) comes before dead.pdf (1 ref).
    # Answers: a.pdf -> not in use -> remove; dead.pdf -> skip.
    r = runner.invoke(app, ["triage", "hr"], input="n\ns\n")
    assert r.exit_code == 0
    assert "Triaged 1 of 2" in r.output
    with session(settings.db_path) as conn:
        doc = DocumentRepository(conn).get_by_url(sid, "https://x/a.pdf")
    assert doc.status is DocStatus.removal_requested
    assert doc.in_active_use is False


def test_doc_board_counts(tmp_path, monkeypatch):
    settings, sid = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    runner.invoke(app, ["doc", "sync", "hr"])
    r = runner.invoke(app, ["doc", "board", "hr"])
    assert r.exit_code == 0
    assert "discovered" in r.output
    assert "total" in r.output
