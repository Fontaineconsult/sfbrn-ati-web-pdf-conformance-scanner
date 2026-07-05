"""Per-document-type remediation playbooks (guided checklists for workers).

Built-in templates distill the researched sequences: Clemson's ordered 9-step
checklist (standard), the AED COP scanned-document branch (scan_ocr), and the
forms/tables acceptance criteria from the Section 508 and Orbis Cascade
materials. Every prompt is answerable yes / no / na by a lightly trained
worker; the acceptance gate is all-yes-or-na (one "no" blocks QA).

Override or extend via ``config/playbooks.yaml``::

    playbooks:
      standard: ["...", "..."]     # replaces the built-in list
      flyers:   ["...", "..."]     # adds a new playbook
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

_CORE = [
    "Document is tagged (run auto-tag first if untagged, then fix the tags)",
    "Reading order is logical in the Tags/Order panel",
    "Headings are tagged hierarchically (H1 > H2 > H3, no skipped levels)",
    "All meaningful images have alt text; decorative images are artifacted",
    "Link text is descriptive (no bare URLs or 'click here')",
    "Document title and language are set in Document Properties",
    "Meaning does not rely on color alone and text contrast is at least 4.5:1",
    "Acrobat's accessibility checker reports no remaining issues",
]

DEFAULT_PLAYBOOKS: dict[str, list[str]] = {
    "standard": _CORE,
    "scan_ocr": [
        "OCR has been run on every scanned page (300 dpi grayscale / 600 dpi color)",
        "OCR suspects were reviewed and corrected",
        "OCR quality spot-checked (e.g. export to Word and read a page)",
        "Blocks OCR could not fix carry an Actual Text property",
        *_CORE,
    ],
    "forms": [
        "Every form field is tagged and has a tooltip/label",
        "Tab order through the fields is logical",
        "Required fields and error conventions are described in text",
        *_CORE,
    ],
    "tables": [
        "Every table's header cells are marked as headers with correct Scope",
        "Merged/spanning cells carry Span settings",
        "Layout-only tables were removed or artifacted",
        *_CORE,
    ],
}


def load_playbooks(path: str | os.PathLike | None = None) -> dict[str, list[str]]:
    """Built-ins merged with (overridden by) ``config/playbooks.yaml`` if present."""
    books = {k: list(v) for k, v in DEFAULT_PLAYBOOKS.items()}
    if path is None:
        return books
    p = Path(path)
    if not p.exists():
        return books
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    for name, prompts in (data.get("playbooks") or {}).items():
        books[str(name)] = [str(x) for x in prompts]
    return books
