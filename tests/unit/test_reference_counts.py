"""Unique-vs-reference counting regressions.

``pdf_files`` stores one row per (pdf_url, parent_url) reference BY DESIGN (the
link graph). Everything that reports "how many PDFs" must count distinct
``pdf_url`` -- these tests pin the call sites that used to count raw rows.
"""

from __future__ import annotations

from pdfscan.config import load_settings
from pdfscan.db import migrate, session
from pdfscan.db.repositories import PdfRepository, ReportRepository, SiteRepository
from pdfscan.models import DiscoveredPdf, PdfReport, Site, SiteConfig
from pdfscan.service import ScannerService


def _seed_site(conn, name="hr"):
    sid = SiteRepository(conn).add(
        Site(id=None, name=name, config=SiteConfig(seeds=["https://x"]))
    )
    return sid


def test_count_unique_collapses_references(conn):
    sid = _seed_site(conn)
    pdfs = PdfRepository(conn)
    # a.pdf linked from two pages (nav + footer) = 2 rows, 1 PDF
    pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p1", sid))
    pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p2", sid))
    pdfs.upsert(DiscoveredPdf("https://x/b.pdf", "https://x/p1", sid))
    assert len(pdfs.list_by_site(sid)) == 3  # reference rows (link graph)
    assert pdfs.count_unique(sid) == 2  # unique documents


def _service(tmp_path):
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    return ScannerService(settings)


def test_list_sites_pdf_count_is_unique(tmp_path):
    svc = _service(tmp_path)
    svc.add_site("hr", ["https://x"])
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p1", sid))
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p2", sid))
    assert svc.list_sites()[0]["pdfs"] == 1


def test_verify_limit_counts_unique_pdfs(tmp_path, monkeypatch):
    """--limit N selects N unique URLs, keeping every reference row of each."""
    svc = _service(tmp_path)
    svc.add_site("hr", ["https://x"])
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p1", sid))
        pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/p2", sid))
        pdfs.upsert(DiscoveredPdf("https://x/b.pdf", "https://x/p1", sid))
        pdfs.upsert(DiscoveredPdf("https://x/c.pdf", "https://x/p1", sid))

    captured: dict = {}

    def _fake_verify_site(conn, rows, settings, cmd, ignore, **kwargs):
        captured["urls"] = [r.pdf_url for r in rows]
        return {"verified": 0, "reused": 0, "failed": 0}

    import pdfscan.pdf.verify as verify_mod

    monkeypatch.setattr(verify_mod, "verify_site", _fake_verify_site)
    monkeypatch.setattr(ScannerService, "_verapdf_cmd", lambda self: "verapdf")

    svc.verify("hr", limit=2)
    # 2 unique PDFs selected; a.pdf keeps BOTH its reference rows
    assert captured["urls"] == ["https://x/a.pdf", "https://x/a.pdf", "https://x/b.pdf"]


def test_classify_rows_no_cross_site_collision(conn, tmp_path):
    """The same pdf_url under two sites keeps per-site classifications."""
    from pdfscan.classify import Label, classify_rows, load_classification_profile
    from pdfscan.config import load_ignore_profiles

    url = "https://cdn.example/shared.pdf"
    sid_a = _seed_site(conn, "site-a")
    sid_b = _seed_site(conn, "site-b")
    pdfs = PdfRepository(conn)
    pid_a = pdfs.upsert(DiscoveredPdf(url, "https://a/p", sid_a))
    pdfs.upsert(DiscoveredPdf(url, "https://b/p", sid_b))
    # verified under site-a only; site-b's copy is still pending
    pdfs.set_verified(pid_a, "h1", None)
    ReportRepository(conn).upsert(PdfReport(pdf_hash="h1", violations=0, tagged=True))

    ignore = load_ignore_profiles(tmp_path / "missing.yaml")
    profile = load_classification_profile(tmp_path / "missing.yaml")
    rows = pdfs.export_rows(None)
    cls = classify_rows(conn, rows, ignore, profile)

    assert cls[("site-a", url)].label is Label.good_to_go
    assert cls[("site-b", url)].label is Label.pending
