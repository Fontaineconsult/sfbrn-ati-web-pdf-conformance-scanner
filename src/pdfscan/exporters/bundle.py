"""Curate a human-named folder of the PDFs that still need remediation.

``verify --save`` stores every downloaded PDF in the content-addressed store
(``remediation/<site>/<hash>.pdf``) -- safe for dedup, but hash-named and not
browsable. For the person doing the fixing, this copies just the
*needs-remediation* PDFs (manual + auto) into a fresh folder beside the report,
under their original, human-readable filenames, so the HTML report can link
each row to its file and offer a single "open the folder" link.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from pdfscan.storage.layout import _url_parts  # reuse: sanitized human filename

# Triage labels whose PDFs a person still has to act on.
REMEDIATION_STATUSES = ("needs_manual_remediation", "fit_for_automated_tagging")


def _unique_name(filename: str, file_hash: str | None, used: set[str]) -> str:
    """A filesystem name not already in ``used`` (case-insensitively).

    Two different PDFs can share a basename (``form.pdf``); disambiguate the
    later one with a short hash suffix, falling back to a numeric counter.
    """
    if filename.lower() not in used:
        return filename
    stem, dot, ext = filename.rpartition(".")
    stem = stem if dot else filename
    ext = f".{ext}" if dot else ""
    if file_hash:
        candidate = f"{stem}-{file_hash[:8]}{ext}"
        if candidate.lower() not in used:
            return candidate
    n = 2
    while f"{stem}-{n}{ext}".lower() in used:
        n += 1
    return f"{stem}-{n}{ext}"


def build_remediation_bundle(
    rows: list[dict],
    dest_dir: str | Path,
    *,
    statuses: tuple[str, ...] = REMEDIATION_STATUSES,
) -> dict[str, str]:
    """Copy each saved needs-remediation PDF into ``dest_dir`` under a
    human-readable, collision-safe name.

    Returns ``{pdf_url: filename}`` for the rows actually copied (empty when
    nothing qualifies). Rows without a saved copy on disk (``--no-save``, a
    failed download, or a file moved since) are silently skipped -- they simply
    get no link. v1 refreshes copies on re-export but does not prune files for
    rows that are no longer needs-remediation.
    """
    dest = Path(dest_dir)
    mapping: dict[str, str] = {}
    used: set[str] = set()
    made_dir = False
    for row in rows:
        if row.get("classification") not in statuses:
            continue
        src = row.get("local_path")
        if not src or not Path(src).exists():
            continue
        url = row.get("pdf_url")
        if not url:
            continue
        _sub, filename = _url_parts(url, row.get("file_hash") or "")
        name = _unique_name(filename, row.get("file_hash"), used)
        used.add(name.lower())
        if not made_dir:
            dest.mkdir(parents=True, exist_ok=True)  # only once a copy is needed
            made_dir = True
        shutil.copy2(src, dest / name)
        mapping[url] = name
    return mapping
