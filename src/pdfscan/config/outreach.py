"""Outreach message templates (log-only drafting; no SMTP by design).

Built-in templates cover the four researched touch types: the initial replace/
fix request, a reminder, an escalation to a manager, and a removal
confirmation request. Merge fields use ``{name}`` syntax and render safely --
an unknown field renders as an empty string rather than raising, so a template
never blocks a draft.

Override or add templates via ``config/outreach_templates.yaml``::

    templates:
      replace_request:
        subject: "..."
        body: |
          ...
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "replace_request": {
        "subject": "Action needed: inaccessible PDFs on {site}",
        "body": (
            "Hello {recipient_name},\n\n"
            "An accessibility scan of {site} found {pdf_count} PDF(s) that do not meet\n"
            "the PDF/UA accessibility standard required under ADA Title II (deadline\n"
            "{deadline}). As the responsible contact, please fix the source documents,\n"
            "replace the files with accessible versions, or remove them if no longer\n"
            "needed:\n\n{pdf_list}\n\n"
            "We can help: reply to this message and we'll walk through the options\n"
            "(remediation, conversion to a web page, or archival where eligible).\n\n"
            "Thank you,\n{sender}"
        ),
    },
    "reminder": {
        "subject": "Reminder: inaccessible PDFs on {site} still need action",
        "body": (
            "Hello {recipient_name},\n\n"
            "Following up on our earlier note -- {pdf_count} PDF(s) on {site} still\n"
            "need to be made accessible before {deadline}:\n\n{pdf_list}\n\n"
            "Please reply with your plan, or let us know if you need help.\n\n"
            "Thank you,\n{sender}"
        ),
    },
    "escalation": {
        "subject": "Escalation: unresolved PDF accessibility issues on {site}",
        "body": (
            "Hello {recipient_name},\n\n"
            "We have contacted the content owner for {site} without a response.\n"
            "{pdf_count} PDF(s) remain inaccessible ahead of the {deadline} ADA\n"
            "Title II deadline:\n\n{pdf_list}\n\n"
            "As manager, could you help us get these resolved or point us to the\n"
            "right person?\n\n"
            "Thank you,\n{sender}"
        ),
    },
    "removal_confirm": {
        "subject": "Please confirm removal of outdated PDFs on {site}",
        "body": (
            "Hello {recipient_name},\n\n"
            "The following PDF(s) on {site} appear outdated or no longer in use.\n"
            "Unused files don't need remediation -- they can simply be removed:\n\n"
            "{pdf_list}\n\n"
            "Please remove them (or tell us they're still needed) by {deadline}.\n"
            "Our scanner will confirm automatically once they're gone.\n\n"
            "Thank you,\n{sender}"
        ),
    },
}


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:  # unknown merge field -> empty
        return ""


def load_outreach_templates(
    path: str | os.PathLike | None = None,
) -> dict[str, dict[str, str]]:
    """Built-ins merged with (overridden by) ``config/outreach_templates.yaml``."""
    templates = {k: dict(v) for k, v in DEFAULT_TEMPLATES.items()}
    if path is None:
        return templates
    p = Path(path)
    if not p.exists():
        return templates
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    for name, tpl in (data.get("templates") or {}).items():
        templates[str(name)] = {
            "subject": str(tpl.get("subject", "")),
            "body": str(tpl.get("body", "")),
        }
    return templates


def render_template(template: dict[str, str], fields: dict[str, object]) -> dict[str, str]:
    safe = _SafeDict({k: "" if v is None else v for k, v in fields.items()})
    return {
        "subject": template.get("subject", "").format_map(safe),
        "body": template.get("body", "").format_map(safe),
    }
