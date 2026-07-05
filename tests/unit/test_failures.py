from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from pdfscan.config import load_settings
from pdfscan.db import migrate, session
from pdfscan.db.repositories import FailureRepository, SiteRepository
from pdfscan.db.repositories.failures import classify_failure
from pdfscan.models import Failure
from pdfscan.service import ScannerError, ScannerService


# --- classify_failure --------------------------------------------------------
def test_classify_crawl_http_status():
    info = classify_failure("crawl https://www.sonoma.edu/its/: HTTP 403")
    assert info["kind"] == "crawl"
    assert info["url"] == "https://www.sonoma.edu/its/"
    assert info["http_status"] == 403


def test_classify_crawl_network_error():
    info = classify_failure("crawl https://h/x: TimeoutError: took too long")
    assert info["kind"] == "crawl"
    assert info["url"] == "https://h/x"
    assert info["http_status"] is None


@pytest.mark.parametrize(
    "msg,kind",
    [
        ("download https://h/a.pdf: 500 Server Error", "download"),
        ("verapdf https://h/a.pdf: process exited 1", "verapdf"),
        ("resolve https://h/box/x: no pdf urls", "resolve"),
        ("save https://h/a.pdf: disk full", "save"),
        ("not a PDF (content): https://h/a.pdf", "content"),
        ("encrypted (needs password): https://h/a.pdf", "encrypted"),
        ("something weird happened", "other"),
    ],
)
def test_classify_kinds(msg, kind):
    assert classify_failure(msg)["kind"] == kind


def test_classify_extracts_url_without_trailing_punctuation():
    info = classify_failure("download https://h/a.pdf: boom")
    assert info["url"] == "https://h/a.pdf"  # trailing ':' stripped


def test_classify_handles_no_url_and_empty():
    assert classify_failure("")["kind"] == "other"
    assert classify_failure("mystery")["url"] is None
    assert classify_failure("mystery")["detail"] == "mystery"


# --- service.failures --------------------------------------------------------
def _service(tmp_path):
    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    with session(settings.db_path) as conn:
        migrate(conn)
    return ScannerService(settings)


def _add_failures(svc, name, messages):
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name(name).id
        repo = FailureRepository(conn)
        for m in messages:
            repo.add(Failure(site_id=sid, pdf_id=None, error_message=m))
        conn.commit()


def test_failures_unknown_site_raises(tmp_path):
    svc = _service(tmp_path)
    with pytest.raises(ScannerError):
        svc.failures("nope")


def test_failures_empty_site(tmp_path):
    svc = _service(tmp_path)
    svc.add_site("its", ["https://www.sonoma.edu/its/"])
    data = svc.failures("its")
    assert data["total"] == 0
    assert data["by_kind"] == {}
    assert data["failures"] == []


def test_failures_single_site_aggregates(tmp_path):
    svc = _service(tmp_path)
    svc.add_site("its", ["https://www.sonoma.edu/its/"])
    _add_failures(
        svc,
        "its",
        [
            "crawl https://www.sonoma.edu/its/: HTTP 403",
            "crawl https://www.sonoma.edu/its/help: HTTP 404",
            "download https://www.sonoma.edu/its/a.pdf: boom",
        ],
    )
    data = svc.failures("its")
    assert data["scope"] == "its"
    assert data["total"] == 3
    assert data["by_kind"] == {"crawl": 2, "download": 1}
    assert data["by_status"] == {"403": 1, "404": 1}
    assert {f["http_status"] for f in data["failures"]} == {403, 404, None}
    assert all(f["site"] == "its" for f in data["failures"])


def test_failures_all_sites(tmp_path):
    svc = _service(tmp_path)
    svc.add_site("its", ["https://www.sonoma.edu/its/"])
    svc.add_site("hr", ["https://www.sonoma.edu/hr/"])
    _add_failures(svc, "its", ["crawl https://www.sonoma.edu/its/: HTTP 403"])
    _add_failures(svc, "hr", ["verapdf https://www.sonoma.edu/hr/a.pdf: exit 1"])
    data = svc.failures(None)
    assert data["scope"] is None
    assert data["total"] == 2
    assert data["by_site"] == {"its": 1, "hr": 1}
    assert data["by_kind"] == {"crawl": 1, "verapdf": 1}


# --- spider crawl-failure capture --------------------------------------------
def _spider(tmp_path):
    from pdfscan.models import Site, SiteConfig
    from pdfscan.resolvers import default_registry
    from pdfscan.scraper.spider import GenericPdfSpider

    settings = load_settings(
        config_path=tmp_path / "missing.yaml",
        overrides={"database": {"path": str(tmp_path / "t.db")}},
    )
    site = Site(id=1, name="s", config=SiteConfig(seeds=["https://h.example/"]))
    return GenericPdfSpider(site=site, app_settings=settings, registry=default_registry([]))


def test_spider_parse_records_http_error(tmp_path):
    from scrapy.http import HtmlResponse, Request

    from pdfscan.scraper.items import FailureItem

    spider = _spider(tmp_path)
    req = Request("https://h.example/blocked")
    resp = HtmlResponse(
        url="https://h.example/blocked",
        status=403,
        request=req,
        body=b"<html>denied</html>",
        encoding="utf-8",
    )
    items = list(spider.parse(resp))
    assert len(items) == 1
    assert isinstance(items[0], FailureItem)
    assert "HTTP 403" in items[0]["error_message"]
    assert items[0]["url"] == "https://h.example/blocked"


def test_spider_parse_ignores_2xx(tmp_path):
    from scrapy.http import HtmlResponse, Request

    from pdfscan.scraper.items import FailureItem

    spider = _spider(tmp_path)
    req = Request("https://h.example/")
    resp = HtmlResponse(
        url="https://h.example/",
        status=200,
        request=req,
        body=b"<html><a href='/a.pdf'>x</a></html>",
        encoding="utf-8",
    )
    items = list(spider.parse(resp))
    assert not any(isinstance(i, FailureItem) for i in items)


def test_spider_errback_records_network_error(tmp_path):
    from pdfscan.scraper.items import FailureItem

    spider = _spider(tmp_path)
    fake = SimpleNamespace(
        request=SimpleNamespace(url="https://h.example/timeout"),
        value=TimeoutError("took too long"),
    )
    items = list(spider._on_error(fake))
    assert len(items) == 1
    assert isinstance(items[0], FailureItem)
    assert "TimeoutError" in items[0]["error_message"]
    assert items[0]["url"] == "https://h.example/timeout"


# --- pipeline persistence + dedup --------------------------------------------
def test_pipeline_persists_and_dedups_crawl_failures(tmp_path):
    from pdfscan.resolvers import default_registry
    from pdfscan.scraper.items import FailureItem
    from pdfscan.scraper.pipelines import PdfPipeline

    svc = _service(tmp_path)
    svc.add_site("its", ["https://www.sonoma.edu/its/"])
    with session(svc.settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("its").id

    spider = SimpleNamespace(
        db_path=str(svc.settings.db_path),
        site=SimpleNamespace(id=sid),
        registry=default_registry([]),
        logger=logging.getLogger("test"),
    )
    pipe = PdfPipeline()
    pipe.open_spider(spider)
    msg = "crawl https://www.sonoma.edu/its/: HTTP 403"
    pipe.process_item(FailureItem(url="https://www.sonoma.edu/its/", error_message=msg), spider)
    # same URL again -> deduped, not re-recorded
    pipe.process_item(FailureItem(url="https://www.sonoma.edu/its/", error_message=msg), spider)
    pipe.process_item(
        FailureItem(url="https://www.sonoma.edu/its/x", error_message="crawl .../x: HTTP 404"),
        spider,
    )
    assert pipe.crawl_errors == 2
    pipe.close_spider(spider)

    with session(svc.settings.db_path) as conn:
        assert FailureRepository(conn).count_by_site(sid) == 2
