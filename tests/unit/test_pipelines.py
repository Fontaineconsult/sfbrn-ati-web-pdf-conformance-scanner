"""Unit tests for PdfPipeline: dedup, persistence, and resolver outcome handling.

The resolver's blocking HTTP runs via deferToThread in production; these tests
exercise the callback (`_after_resolve`) and persistence logic directly so no
reactor is needed.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from scrapy.exceptions import DropItem

from pdfscan.db.engine import get_connection
from pdfscan.db.repositories import FailureRepository, PdfRepository, SiteRepository
from pdfscan.db.schema import create_all
from pdfscan.models import Site, SiteConfig
from pdfscan.scraper.items import FailureItem, PdfItem
from pdfscan.scraper.pipelines import PdfPipeline

PARENT = "https://x/page"


def _spider(tmp_path, registry=None):
    db_path = tmp_path / "t.db"
    conn = get_connection(db_path)
    create_all(conn)
    sid = SiteRepository(conn).add(
        Site(id=None, name="t", config=SiteConfig(seeds=["https://x"]))
    )
    conn.commit()
    conn.close()
    return SimpleNamespace(
        db_path=db_path,
        registry=registry,
        site=SimpleNamespace(id=sid),
        logger=logging.getLogger("test-pipeline"),
    )


def _open(tmp_path, registry=None):
    spider = _spider(tmp_path, registry)
    pipe = PdfPipeline()
    pipe.open_spider(spider)
    return pipe, spider


def test_direct_pdf_persisted_and_deduped(tmp_path):
    pipe, spider = _open(tmp_path)
    item = PdfItem(pdf_url="https://x/a.pdf", parent_url=PARENT)
    pipe.process_item(item, spider)
    pipe.process_item(item, spider)  # same (url, parent) -> deduped in-run
    assert pipe.persisted == 1
    rows = PdfRepository(pipe.conn).list_by_site(spider.site.id)
    assert [r.pdf_url for r in rows] == ["https://x/a.pdf"]
    pipe.close_spider(spider)


def test_after_resolve_persists_each_pdf_url(tmp_path):
    pipe, spider = _open(tmp_path)
    item = PdfItem(
        html_url="https://box/share", parent_url=PARENT,
        needs_resolution=True, via_resolver="box", offsite=True,
    )
    result = SimpleNamespace(error=None, pdf_urls=["https://dl/a.pdf", "https://dl/b.pdf"])
    out = pipe._after_resolve(result, item, spider)
    assert out is item
    assert pipe.resolved == 1
    rows = PdfRepository(pipe.conn).list_by_site(spider.site.id)
    assert sorted(r.pdf_url for r in rows) == ["https://dl/a.pdf", "https://dl/b.pdf"]
    assert all(r.via_resolver == "box" and r.offsite for r in rows)
    pipe.close_spider(spider)


def test_after_resolve_failure_records_and_drops(tmp_path):
    pipe, spider = _open(tmp_path)
    item = PdfItem(html_url="https://box/bad", parent_url=PARENT, needs_resolution=True)
    result = SimpleNamespace(error="boom", pdf_urls=[])
    with pytest.raises(DropItem):
        pipe._after_resolve(result, item, spider)
    assert pipe.unresolved == 1
    fails = FailureRepository(pipe.conn).list_by_site(spider.site.id)
    assert any("resolve https://box/bad" in f.error_message for f in fails)
    pipe.close_spider(spider)


def test_failure_item_deduped_by_url(tmp_path):
    pipe, spider = _open(tmp_path)
    item = FailureItem(url="https://x/403", error_message="HTTP 403 on https://x/403")
    pipe.process_item(item, spider)
    pipe.process_item(item, spider)
    assert pipe.crawl_errors == 1
    assert len(FailureRepository(pipe.conn).list_by_site(spider.site.id)) == 1
    pipe.close_spider(spider)
