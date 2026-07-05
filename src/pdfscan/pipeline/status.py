"""Refresh 404 status for discovered PDFs and their parent pages."""

from __future__ import annotations

import sqlite3

from pdfscan.config import Settings
from pdfscan.db.repositories import PdfRepository
from pdfscan.utils.http import build_session, head_status


def refresh_404(conn: sqlite3.Connection, site_id: int, settings: Settings) -> dict[str, int]:
    """HEAD every unique PDF URL and parent page once; update flags on all rows.

    Rows are per-(pdf_url, parent_url) reference, so both URLs are cached --
    counts report unique URLs checked/404'd, not reference rows.
    """
    pdfs = PdfRepository(conn)
    sess = build_session(settings.get("scrapy.user_agent", "pdfscan/0.1"))
    timeout = int(settings.get("download.timeout", 30))

    url_cache: dict[str, int | None] = {}
    parent_cache: dict[str, int | None] = {}
    for pdf in pdfs.list_by_site(site_id):
        if pdf.pdf_url not in url_cache:
            url_cache[pdf.pdf_url] = head_status(pdf.pdf_url, timeout=timeout, session=sess)
        if pdf.parent_url not in parent_cache:
            parent_cache[pdf.parent_url] = head_status(pdf.parent_url, timeout=timeout, session=sess)
        pdfs.set_404(
            pdf.id,
            url_cache[pdf.pdf_url] == 404,
            parent_cache[pdf.parent_url] == 404,
        )
    return {
        "checked": len(url_cache),
        "pdf_404": sum(1 for s in url_cache.values() if s == 404),
        "parent_404": sum(1 for s in parent_cache.values() if s == 404),
    }
