"""Item pipeline: resolve special-case links, dedup, and persist PDF rows.

The plan describes three stages (resolve -> dedup -> persist); they are combined
into one cohesive pipeline because resolution can fan a single resolver link into
multiple concrete PDFs, which is awkward to express as item-out stages. Each
concern stays in its own private method.
"""

from __future__ import annotations

from scrapy.exceptions import DropItem
from twisted.internet.threads import deferToThread

from pdfscan.db.engine import enable_wal, get_connection
from pdfscan.db.repositories import FailureRepository, PdfRepository
from pdfscan.models import DiscoveredPdf, Failure
from pdfscan.scraper.items import FailureItem


class PdfPipeline:
    def open_spider(self, spider) -> None:
        self.conn = get_connection(spider.db_path, check_same_thread=False)
        enable_wal(self.conn)
        self.pdfs = PdfRepository(self.conn)
        self.failures = FailureRepository(self.conn)
        self.registry = spider.registry
        self.site_id = spider.site.id
        self.seen: set[tuple[str, str]] = set()
        self.error_seen: set[str] = set()
        self.persisted = 0
        self.persist_errors = 0
        self.resolved = 0
        self.unresolved = 0
        self.crawl_errors = 0

    def close_spider(self, spider) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()
        spider.logger.info(
            "pdfscan: persisted=%d persist_errors=%d resolved=%d unresolved=%d crawl_errors=%d",
            self.persisted,
            self.persist_errors,
            self.resolved,
            self.unresolved,
            self.crawl_errors,
        )

    def process_item(self, item, spider):
        if isinstance(item, FailureItem):
            self._record_crawl_failure(item)
            return item

        if item.get("needs_resolution"):
            # Resolution does blocking HTTP; run it off the reactor thread so a
            # slow share-host can't stall the whole crawl. DB writes stay on the
            # reactor thread (the callback runs there).
            d = deferToThread(self.registry.resolve, item["html_url"])
            d.addCallback(self._after_resolve, item, spider)
            return d

        self._persist(item, [item["pdf_url"]], spider)
        return item

    def _after_resolve(self, result, item, spider):
        html_url = item["html_url"]
        if result.error or not result.pdf_urls:
            self.unresolved += 1
            self.failures.add(
                Failure(
                    site_id=self.site_id,
                    pdf_id=None,
                    error_message=f"resolve {html_url}: {result.error or 'no pdf urls'}",
                )
            )
            self.conn.commit()
            raise DropItem(f"unresolved: {html_url}")
        self.resolved += 1
        self._persist(item, list(result.pdf_urls), spider)
        return item

    def _persist(self, item, urls: list[str], spider) -> None:
        parent = item["parent_url"]
        via = item.get("via_resolver")
        offsite = bool(item.get("offsite"))
        for url in urls:
            key = (url, parent)
            if key in self.seen:
                continue
            self.seen.add(key)
            try:
                self.pdfs.upsert(
                    DiscoveredPdf(
                        pdf_url=url,
                        parent_url=parent,
                        site_id=self.site_id,
                        via_resolver=via,
                        offsite=offsite,
                    )
                )
                self.persisted += 1
            except Exception as exc:  # pragma: no cover - defensive
                self.persist_errors += 1
                spider.logger.error("pdfscan: persist FAILED for %s: %s", url, exc)
        self.conn.commit()

    # -- helpers ----------------------------------------------------------------
    def _record_crawl_failure(self, item: FailureItem) -> None:
        """Persist a crawl-time failure, deduped by URL so one bad host that
        rejects every page produces a single diagnostic row, not a flood."""
        url = item.get("url") or "?"
        if url in self.error_seen:
            return
        self.error_seen.add(url)
        self.failures.add(
            Failure(site_id=self.site_id, pdf_id=None, error_message=item["error_message"])
        )
        self.crawl_errors += 1
        self.conn.commit()

