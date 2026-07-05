from __future__ import annotations

import scrapy


class PdfItem(scrapy.Item):
    """A discovered PDF, or a resolver link to be resolved into PDF URLs."""

    pdf_url = scrapy.Field()  # set for direct PDFs
    html_url = scrapy.Field()  # set for resolver links (needs_resolution=True)
    parent_url = scrapy.Field()
    needs_resolution = scrapy.Field()
    offsite = scrapy.Field()
    via_resolver = scrapy.Field()
    filename = scrapy.Field()


class FailureItem(scrapy.Item):
    """A crawl-time failure to record for diagnostics.

    Emitted by the spider for non-2xx page responses (403/404/5xx) and for
    network/transport errors (DNS, timeouts, connection resets). The pipeline
    persists these as ``failure`` rows so ``pdfscan failures`` can report why a
    crawl found nothing (e.g. a Cloudflare 403 on the seed). ``error_message``
    is the human-readable diagnostic; ``url`` is used to dedup within a run.
    """

    url = scrapy.Field()
    error_message = scrapy.Field()
