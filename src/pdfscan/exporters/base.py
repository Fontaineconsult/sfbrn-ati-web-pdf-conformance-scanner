"""Shared row collection for exporters."""

from __future__ import annotations

from pdfscan.classify import classify_rows, load_classification_profile
from pdfscan.config import Settings, load_ignore_profiles
from pdfscan.db import session
from pdfscan.db.repositories import PdfRepository, SiteRepository

# Stable column order for tabular exports.
COLUMNS = [
    "site",
    "owner",
    "responsible",
    "pdf_url",
    "references",
    "parent_url",
    "parent_urls",
    "scanned_at",
    "offsite",
    "via_resolver",
    "archived",
    "removed",
    "pdf_404",
    "parent_404",
    "file_hash",
    "violations",
    "failed_checks",
    "tagged",
    "image_only",
    "text_type",
    "title_set",
    "language_set",
    "page_count",
    "has_form",
    "has_table",
    "complex_graphic",
    "classification",
    "classification_reason",
    "local_path",
]


def collapse_references(rows: list[dict]) -> list[dict]:
    """Collapse per-reference rows to one row per unique PDF (``site`` + ``pdf_url``).

    ``pdf_files`` stores one row per (pdf_url, parent_url) *reference* by design --
    the link graph -- so a PDF linked from many pages appears many times. This folds
    those into a single record and communicates the multiplicity explicitly:

      - ``references``:  how many pages link this PDF (the rows collapsed).
      - ``parent_urls``: the distinct linking pages, ``"; "``-joined
                         (``parent_url`` keeps the first, as a representative).

    All veraPDF/report columns are identical across a group (they join on the shared
    ``file_hash``), so the representative row preserves them. Status flags that can
    vary per reference are OR-folded (``pdf_404``/``archived`` = true if any).
    """
    groups: dict[tuple, dict] = {}
    order: list[tuple] = []
    for r in rows:
        key = (r.get("site"), r.get("pdf_url"))
        g = groups.get(key)
        if g is None:
            g = dict(r)
            g["references"] = 0
            g["_parents"] = []
            groups[key] = g
            order.append(key)
        g["references"] += 1
        parent = r.get("parent_url")
        if parent and parent not in g["_parents"]:
            g["_parents"].append(parent)
        for flag in ("pdf_404", "archived"):
            if r.get(flag):
                g[flag] = r[flag]
    out: list[dict] = []
    for key in order:
        g = groups[key]
        parents = g.pop("_parents")
        g["parent_url"] = parents[0] if parents else g.get("parent_url")
        g["parent_urls"] = "; ".join(parents)
        out.append(g)
    return out


def collect_rows(
    settings: Settings, site_name: str | None = None, *, collapse: bool = True
) -> list[dict]:
    """Return flat joined rows (pdf_files + pdf_report) for a site or all sites.

    Each row carries the read-time remediation ``classification`` and its
    ``classification_reason`` (good_to_go / fit_for_automated_tagging /
    needs_manual_remediation), derived from the ignore + classification policies.

    By default rows are **collapsed to one per unique PDF** (see
    :func:`collapse_references`) with a ``references`` count, so exports report
    documents rather than link occurrences. Pass ``collapse=False`` for the raw
    one-row-per-reference view (e.g. to see every page that links a PDF).
    """
    ignore = load_ignore_profiles(
        settings.resolve_path(
            settings.get("verapdf.ignore_profiles") or "config/ignore_profiles.yaml"
        )
    )
    profile = load_classification_profile(
        settings.resolve_path(
            settings.get("classification.profile") or "config/classification.yaml"
        )
    )
    with session(settings.db_path) as conn:
        site_id = None
        if site_name:
            site = SiteRepository(conn).get_by_name(site_name)
            if site is None:
                raise ValueError(f"No such site '{site_name}'")
            site_id = site.id
        rows = PdfRepository(conn).export_rows(site_id)
        cls = classify_rows(conn, rows, ignore, profile)

    if collapse:
        rows = collapse_references(rows)
    else:
        rows = [{**r, "references": 1, "parent_urls": r.get("parent_url")} for r in rows]

    out: list[dict] = []
    for row in rows:
        rec = {col: row.get(col) for col in COLUMNS}  # stable column set/order
        c = cls[(row.get("site"), row["pdf_url"])]
        rec["classification"] = c.label.value
        rec["classification_reason"] = c.reason
        out.append(rec)
    return out
