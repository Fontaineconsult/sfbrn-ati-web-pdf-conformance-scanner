from __future__ import annotations

import re

from pdfscan.db.repositories.base import BaseRepository
from pdfscan.models import Failure

# Failures are recorded as free-text ``error_message`` strings shaped like
# ``"<kind> <url>: <detail>"`` (see pdf/verify.py, scraper/pipelines.py, and the
# spider's crawl-failure path). classify_failure() parses that convention back
# into structured fields for the diagnostic report, without a schema migration.
_KIND_PREFIXES = ("crawl", "download", "verapdf", "resolve", "save")
_URL_RE = re.compile(r"https?://[^\s]+")
_HTTP_RE = re.compile(r"\bHTTP\s+(\d{3})\b")


def classify_failure(message: str) -> dict:
    """Parse a failure ``error_message`` into ``{kind, url, http_status, detail}``.

    ``kind`` is one of crawl/download/verapdf/resolve/save/content/encrypted/other.
    ``url`` and ``http_status`` are extracted when present (else ``None``). The
    original message is preserved as ``detail``. Pure and total -- never raises.
    """
    msg = (message or "").strip()
    lowered = msg.lower()
    first = lowered.split(" ", 1)[0] if lowered else ""
    if first in _KIND_PREFIXES:
        kind = first
    elif lowered.startswith("not a pdf"):
        kind = "content"
    elif lowered.startswith("encrypted"):
        kind = "encrypted"
    else:
        kind = "other"

    url_match = _URL_RE.search(msg)
    url = url_match.group(0).rstrip("):.,;") if url_match else None
    status_match = _HTTP_RE.search(msg)
    http_status = int(status_match.group(1)) if status_match else None
    return {"kind": kind, "url": url, "http_status": http_status, "detail": msg}


class FailureRepository(BaseRepository):
    def add(self, failure: Failure) -> int:
        cur = self.conn.execute(
            "INSERT INTO failure (site_id, pdf_id, error_message) VALUES (?, ?, ?)",
            (failure.site_id, failure.pdf_id, failure.error_message),
        )
        return int(cur.lastrowid)

    def _rows_to_failures(self, rows) -> list[Failure]:
        return [
            Failure(
                id=r["id"],
                site_id=r["site_id"],
                pdf_id=r["pdf_id"],
                error_message=r["error_message"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list_by_site(self, site_id: int) -> list[Failure]:
        rows = self.conn.execute(
            "SELECT * FROM failure WHERE site_id = ? ORDER BY id", (site_id,)
        ).fetchall()
        return self._rows_to_failures(rows)

    def list_all(self) -> list[Failure]:
        """Every failure across all sites, oldest first (for session-wide reports)."""
        rows = self.conn.execute("SELECT * FROM failure ORDER BY id").fetchall()
        return self._rows_to_failures(rows)

    def count_by_site(self, site_id: int) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM failure WHERE site_id = ?", (site_id,)
        ).fetchone()
        return int(row[0])

    def counts_by_site(self) -> dict[int, int]:
        """Failure counts grouped by ``site_id`` (one query, for the session overview)."""
        rows = self.conn.execute(
            "SELECT site_id, COUNT(*) AS n FROM failure GROUP BY site_id"
        ).fetchall()
        return {r["site_id"]: int(r["n"]) for r in rows if r["site_id"] is not None}
