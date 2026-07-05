from __future__ import annotations

import csv
import json

from openpyxl import load_workbook

from pdfscan.exporters import COLUMNS, export_csv, export_excel, export_json


def _sample():
    row = dict.fromkeys(COLUMNS, None)
    row.update({"site": "hr", "pdf_url": "https://x/a.pdf", "violations": 3,
                "tagged": 1, "page_count": 5, "offsite": 0})
    return [row]


def test_collapse_references_folds_duplicate_pdf_rows():
    from pdfscan.exporters import collapse_references

    rows = [
        {"site": "hr", "pdf_url": "https://x/p.pdf", "parent_url": "https://x/a",
         "violations": 3, "tagged": 1},
        {"site": "hr", "pdf_url": "https://x/p.pdf", "parent_url": "https://x/b",
         "violations": 3, "tagged": 1},
        {"site": "hr", "pdf_url": "https://x/p.pdf", "parent_url": "https://x/c",
         "violations": 3, "tagged": 1},
        {"site": "hr", "pdf_url": "https://x/other.pdf", "parent_url": "https://x/a",
         "violations": 0, "tagged": 1},
    ]
    out = collapse_references(rows)
    assert len(out) == 2  # two unique PDFs
    p = next(r for r in out if r["pdf_url"].endswith("p.pdf"))
    assert p["references"] == 3
    assert p["parent_url"] == "https://x/a"  # first, representative
    assert p["parent_urls"] == "https://x/a; https://x/b; https://x/c"
    assert p["violations"] == 3  # report fields preserved
    other = next(r for r in out if r["pdf_url"].endswith("other.pdf"))
    assert other["references"] == 1


def test_collapse_references_or_folds_404_and_archived_flags():
    from pdfscan.exporters import collapse_references

    rows = [
        {"site": "s", "pdf_url": "https://x/p.pdf", "parent_url": "https://x/a", "pdf_404": 0},
        {"site": "s", "pdf_url": "https://x/p.pdf", "parent_url": "https://x/b", "pdf_404": 1},
    ]
    out = collapse_references(rows)
    assert len(out) == 1 and out[0]["pdf_404"] == 1  # true if any reference saw it


def test_collect_rows_collapses_by_default(tmp_path):
    from pdfscan.config import load_settings
    from pdfscan.db import migrate, session
    from pdfscan.db.repositories import PdfRepository, SiteRepository
    from pdfscan.exporters.base import collect_rows
    from pdfscan.models import DiscoveredPdf, Site, SiteConfig

    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
        sid = SiteRepository(conn).upsert(Site(id=None, name="hr", config=SiteConfig(seeds=["u"])))
        pdfs = PdfRepository(conn)
        for parent in ("https://x/a", "https://x/b", "https://x/c"):
            pdfs.upsert(DiscoveredPdf("https://x/p.pdf", parent, sid))
        conn.commit()

    collapsed = collect_rows(settings, "hr")  # default collapse=True
    assert len(collapsed) == 1 and collapsed[0]["references"] == 3
    expanded = collect_rows(settings, "hr", collapse=False)  # raw link graph
    assert len(expanded) == 3 and all(r["references"] == 1 for r in expanded)


def test_csv_roundtrip(tmp_path):
    p = export_csv(_sample(), tmp_path / "o.csv")
    with open(p, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0].keys()) == COLUMNS
    assert rows[0]["site"] == "hr"
    assert rows[0]["violations"] == "3"


def test_json_roundtrip(tmp_path):
    p = export_json(_sample(), tmp_path / "o.json")
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data[0]["pdf_url"].endswith("a.pdf")
    assert data[0]["page_count"] == 5


def test_excel_headers_and_rows(tmp_path):
    p = export_excel(_sample(), tmp_path / "o.xlsx")
    ws = load_workbook(p).active
    assert [c.value for c in ws[1]] == COLUMNS
    assert ws.max_row == 2


def test_collect_rows_adds_classification(tmp_path):
    from pdfscan.config import load_settings
    from pdfscan.db import migrate, session
    from pdfscan.db.repositories import PdfRepository, ReportRepository, SiteRepository
    from pdfscan.exporters.base import collect_rows
    from pdfscan.models import DiscoveredPdf, PdfReport, Site, SiteConfig

    assert "classification" in COLUMNS and "classification_reason" in COLUMNS
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
        sid = SiteRepository(conn).upsert(Site(id=None, name="hr", config=SiteConfig(seeds=["u"])))
        pdfs = PdfRepository(conn)
        pid = pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/", sid))
        pdfs.set_verified(pid, "h", None)
        ReportRepository(conn).upsert(PdfReport(pdf_hash="h", violations=0, tagged=True))
        conn.commit()

    rows = collect_rows(settings, "hr")
    assert rows[0]["classification"] == "good_to_go"
    assert rows[0]["classification_reason"]


def _classified_rows():
    def row(**over):
        base = dict.fromkeys(COLUMNS, None)
        base.update({"site": "hr", "offsite": 0, "failed_checks": 0})
        base.update(over)
        return base

    return [
        row(pdf_url="https://x/good.pdf", violations=0, tagged=1, title_set=1, language_set=1,
            page_count=2, classification="good_to_go", classification_reason="tagged, no counted violations"),
        row(pdf_url="https://x/scan.pdf", violations=12, tagged=1, image_only=1, has_form=1,
            failed_checks=500, page_count=1, classification="needs_manual_remediation",
            classification_reason="image-only / scanned PDF needs OCR"),
        row(pdf_url="https://x/pending.pdf", violations=None, classification="pending"),
    ]


def test_export_html_groups_and_demarcates_status(tmp_path):
    from pdfscan.exporters import export_html, render_html

    doc = render_html(_classified_rows())
    # status sections present
    assert "Needs manual remediation" in doc
    assert "Good to go" in doc
    assert "Pending verification" in doc
    # status colour-coding hooks + flags
    assert 'class="status manual"' in doc
    assert "image-only" in doc and "form" in doc
    # rows rendered with links
    assert "good.pdf" in doc and "scan.pdf" in doc
    # summary tiles
    assert "Needs manual" in doc and "Auto-taggable" in doc

    p = export_html(_classified_rows(), tmp_path / "report.html")
    assert p.exists()
    assert p.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_export_html_escapes_content(tmp_path):
    from pdfscan.exporters import render_html

    rows = [
        {
            **dict.fromkeys(COLUMNS, None),
            "site": "hr",
            "pdf_url": "https://x/a.pdf?q=<script>",
            "violations": 0,
            "tagged": 1,
            "classification": "good_to_go",
        }
    ]
    doc = render_html(rows)
    # The URL's injected tag must be escaped (the report's own inlined <script> is fine).
    assert "q=<script>" not in doc
    assert "&lt;script&gt;" in doc


def test_export_html_shows_parent_page():
    from pdfscan.exporters import render_html

    rows = [
        {
            **dict.fromkeys(COLUMNS, None),
            "site": "hr",
            "pdf_url": "https://x/scan.pdf",
            "parent_url": "https://hr.example/policies/index.html",
            "violations": 3,
            "tagged": 1,
            "classification": "needs_manual_remediation",
        }
    ]
    doc = render_html(rows)
    assert ">Found on</th>" in doc  # parent page has its own column
    assert 'href="https://hr.example/policies/index.html"' in doc  # linked parent page
    assert "hr.example/policies/index.html" in doc  # de-schemed display text


def test_export_html_is_full_width():
    from pdfscan.exporters import render_html

    # No centered narrow column / large side margins.
    assert "max-width:none" in render_html(_classified_rows())


def test_export_html_includes_inline_navigation():
    from pdfscan.exporters import render_html

    doc = render_html(_classified_rows())
    assert 'id="q"' in doc  # live search box
    assert 'class="chip active" data-filter="all"' in doc  # status filter chips
    assert 'data-filter="manual"' in doc
    assert 'th class="sortable"' in doc  # click-to-sort numeric headers
    assert "data-search=" in doc  # per-row searchable text
    assert "addEventListener" in doc  # inlined vanilla JS, no external deps
    assert "://" not in doc.split("<script>")[-1]  # script is inline, not a src= URL


def test_export_html_merges_flags_and_reason():
    from pdfscan.exporters import render_html

    rows = [
        {
            **dict.fromkeys(COLUMNS, None),
            "site": "hr",
            "pdf_url": "https://x/scan.pdf",
            "violations": 12,
            "tagged": 1,
            "image_only": 1,
            "classification": "needs_manual_remediation",
            "classification_reason": "image-only / scanned PDF needs OCR",
        }
    ]
    doc = render_html(rows)
    assert ">Notes</th>" in doc  # single merged column
    assert ">Flags</th>" not in doc and ">Reason</th>" not in doc  # the two are gone
    # both the flag badge and the reason live in the one Notes cell
    assert "image-only" in doc and "scanned PDF needs OCR" in doc
    assert 'class="badges"' in doc and 'class="reason"' in doc


def test_export_html_body_text_weight_bumped():
    from pdfscan.exporters import render_html

    assert "font-weight:500" in render_html(_classified_rows())


def test_export_html_accessibility_hooks():
    from pdfscan.exporters import render_html

    doc = render_html(_classified_rows())
    assert "<html lang='en'>" in doc
    assert 'scope="col"' in doc  # data-table headers are associated
    assert '<caption class="vh">' in doc  # per-table caption for screen readers
    assert 'aria-sort="none"' in doc  # sortable columns expose sort state
    assert 'tabindex="0"' in doc  # sortable headers are keyboard-focusable
    assert "aria-pressed=" in doc  # filter chips expose pressed state
    assert 'aria-live="polite"' in doc  # result count is announced


def _file_rows(tmp_path):
    """Two needs-remediation rows with real saved copies on disk, plus a
    good_to_go row whose (also-present) copy must NOT be bundled."""
    src1 = tmp_path / "src1.pdf"
    src1.write_bytes(b"%PDF-1.7 one")
    src2 = tmp_path / "src2.pdf"
    src2.write_bytes(b"%PDF-1.7 two")
    src3 = tmp_path / "src3.pdf"
    src3.write_bytes(b"%PDF-1.7 three")

    def row(**over):
        base = dict.fromkeys(COLUMNS, None)
        base.update({"site": "hr", "offsite": 0, "failed_checks": 0})
        base.update(over)
        return base

    return [
        row(pdf_url="https://x/docs/policy.pdf", file_hash="aaaa1111", violations=9,
            tagged=1, image_only=1, page_count=3, local_path=str(src1),
            classification="needs_manual_remediation",
            classification_reason="image-only / scanned PDF needs OCR"),
        row(pdf_url="https://x/forms/apply.pdf", file_hash="bbbb2222", violations=2,
            tagged=1, page_count=1, local_path=str(src2),
            classification="fit_for_automated_tagging",
            classification_reason="few violations, auto-taggable"),
        row(pdf_url="https://x/ok.pdf", file_hash="cccc3333", violations=0, tagged=1,
            title_set=1, language_set=1, page_count=2, local_path=str(src3),
            classification="good_to_go", classification_reason="tagged, no counted violations"),
    ]


def test_export_html_links_local_copies(tmp_path):
    from pdfscan.exporters import export_html

    out = tmp_path / "report.html"
    export_html(_file_rows(tmp_path), out, with_files=True)

    files_dir = tmp_path / "hr_files"
    assert files_dir.is_dir()
    # Only the two needs-remediation PDFs are copied (good_to_go excluded).
    assert sorted(p.name for p in files_dir.iterdir()) == ["apply.pdf", "policy.pdf"]

    doc = out.read_text(encoding="utf-8")
    assert "href='hr_files/policy.pdf'" in doc  # per-row link, relative
    assert "href='hr_files/apply.pdf'" in doc
    assert 'href="hr_files/"' in doc  # one folder link
    assert "Open saved local copy of" in doc  # per-PDF aria-label
    assert '<p class="filesbar">' in doc  # the folder bar element is rendered
    assert "C:" not in doc and str(tmp_path) not in doc  # no absolute paths leaked
    assert "hr_files/ok.pdf" not in doc  # good_to_go file is not linked


def test_export_html_no_files_by_default(tmp_path):
    from pdfscan.exporters import export_html

    out = tmp_path / "report.html"
    export_html(_file_rows(tmp_path), out)  # no with_files

    assert not (tmp_path / "hr_files").exists()  # nothing copied
    doc = out.read_text(encoding="utf-8")
    # The classes are always defined in CSS; assert no link element is rendered.
    assert "<div class='localcopy'>" not in doc
    assert '<p class="filesbar">' not in doc


def test_build_remediation_bundle_collision(tmp_path):
    from pdfscan.exporters import build_remediation_bundle

    a = tmp_path / "a.pdf"
    a.write_bytes(b"A")
    b = tmp_path / "b.pdf"
    b.write_bytes(b"B")
    rows = [
        {**dict.fromkeys(COLUMNS, None), "pdf_url": "https://x/d1/report.pdf",
         "file_hash": "1111aaaa", "local_path": str(a),
         "classification": "needs_manual_remediation"},
        {**dict.fromkeys(COLUMNS, None), "pdf_url": "https://x/d2/report.pdf",
         "file_hash": "2222bbbb", "local_path": str(b),
         "classification": "needs_manual_remediation"},
    ]
    dest = tmp_path / "bundle"
    mapping = build_remediation_bundle(rows, dest)

    assert len(mapping) == 2
    on_disk = {p.name for p in dest.iterdir()}
    assert set(mapping.values()) == on_disk  # every mapping entry is a real file
    assert len(on_disk) == 2  # the basename clash was disambiguated
    assert "report.pdf" in on_disk


def test_build_remediation_bundle_skips_missing(tmp_path):
    from pdfscan.exporters import build_remediation_bundle

    real = tmp_path / "real.pdf"
    real.write_bytes(b"R")
    rows = [
        # needs remediation but no saved copy -> skipped
        {**dict.fromkeys(COLUMNS, None), "pdf_url": "https://x/none.pdf",
         "file_hash": "h1", "local_path": None,
         "classification": "needs_manual_remediation"},
        # needs remediation, path doesn't exist -> skipped
        {**dict.fromkeys(COLUMNS, None), "pdf_url": "https://x/gone.pdf",
         "file_hash": "h2", "local_path": str(tmp_path / "missing.pdf"),
         "classification": "needs_manual_remediation"},
        # good_to_go with a real copy -> excluded by status
        {**dict.fromkeys(COLUMNS, None), "pdf_url": "https://x/ok.pdf",
         "file_hash": "h3", "local_path": str(real),
         "classification": "good_to_go"},
    ]
    dest = tmp_path / "bundle"
    mapping = build_remediation_bundle(rows, dest)

    assert mapping == {}
    assert not dest.exists()  # no empty folder created


def test_collect_rows_includes_owner_and_responsible(tmp_path):
    from pdfscan.config import load_settings
    from pdfscan.db import migrate, session
    from pdfscan.db.repositories import (
        PdfRepository,
        PersonRepository,
        ReportRepository,
        SiteOwnerRepository,
        SiteRepository,
    )
    from pdfscan.exporters.base import collect_rows
    from pdfscan.models import (
        DiscoveredPdf,
        PdfReport,
        Person,
        Site,
        SiteConfig,
        SiteOwner,
    )

    assert "owner" in COLUMNS and "responsible" in COLUMNS
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
        sid = SiteRepository(conn).upsert(Site(id=None, name="hr", config=SiteConfig(seeds=["u"])))
        oid = SiteOwnerRepository(conn).upsert(SiteOwner(id=None, key="grp", label="HR Web"))
        SiteRepository(conn).set_owner("hr", oid)
        people = PersonRepository(conn)
        pid = people.upsert(Person(id=None, employee_id="e1", full_name="Ann", email="ann@x"))
        people.add_membership(pid, oid)
        pdfs = PdfRepository(conn)
        fid = pdfs.upsert(DiscoveredPdf("https://x/a.pdf", "https://x/", sid))
        pdfs.set_verified(fid, "h", None)
        ReportRepository(conn).upsert(PdfReport(pdf_hash="h", violations=0, tagged=True))
        conn.commit()

    rows = collect_rows(settings, "hr")
    assert rows[0]["owner"] == "grp"
    assert "ann@x" in (rows[0]["responsible"] or "")
