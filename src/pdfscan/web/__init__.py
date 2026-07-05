"""`pdfscan serve` web UI: the fourth thin adapter over ScannerService.

Server-rendered pages (Jinja2, classic forms, no JS build chain) for the two
audiences that will never touch the CLI or MCP: the project manager (board,
queue, outreach, approvals) and remediators/QA (claim -> checklist -> upload ->
review). Every action routes through the facade, so transition rules, the
four-eyes QA check, scanner-only states, and the audit trail hold unchanged.
"""

from pdfscan.web.app import create_app

__all__ = ["create_app"]
