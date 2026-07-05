"""pdfscan MCP server (thin FastMCP adapter over :mod:`pdfscan.mcp.handlers`).

Exposes the full ScannerService surface -- sites, crawl/verify/pipeline, the
three-signal classifier, ownership/responsible-people tracking, exports
(including the HTML report), and maintenance -- as MCP tools so Claude Desktop
can drive the scanner. The handlers carry all logic, error-guarding, and
DB auto-migration; this module only wires them to FastMCP.

Run: ``pdfscan-mcp`` (stdio). Point it at the right database by launching it from
the project root, or set ``PDFSCAN_CONFIG`` / ``PDFSCAN_DB_PATH``.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from pdfscan.mcp import handlers

_INSTRUCTIONS = """\
pdfscan crawls websites for PDFs, verifies PDF/UA accessibility with veraPDF,
classifies each PDF (good_to_go / fit_for_automated_tagging /
needs_manual_remediation), and manages the full remediation LIFECYCLE:
triage -> work queue -> QA -> owner outreach -> scanner-confirmed completion.

Scan workflow:
  1. doctor() to confirm veraPDF/Java (setup_verapdf() if not).
  2. add_site(name, seeds) then crawl_site(name) then verify_site(name).
  3. site_status(name) / session_overview() for summaries; pdf_rules(name, url)
     to see why a PDF fails; export_results(name, "html") for a report.

Lifecycle workflow (after verify):
  4. list_documents(name, needs_triage=true) then triage_document(id, disposition)
     per the decision tree, or auto_triage(name) for rule-based proposals.
  5. Work queue: claim_next_task(email) -> answer_checklist / verify_task_file ->
     qa_next / qa_review (reviewer must differ from worker).
  6. Outreach: outreach_draft(template, site=..., doc_ids=[...]) renders a
     message; request_outreach_send(message_id) STAGES it -- a human approves
     and sends (check list_approvals() for the verdict). outreach_due() is the
     chase list; outreach_escalate(thread_id) goes up the management ladder.
  7. recheck_site(name) closes the loop: it alone confirms removals (HTTP 404)
     and republished/replaced files (download + re-verify) into
     confirmed_removed / confirmed_live. Never claim completion -- recheck it.

Hard rules for agents: scanner-only states (verified/compliant/confirmed_*)
cannot be entered via advance_document; outreach cannot be sent directly (only
staged); bulk auto_triage(apply=true) is also staged for human approval. Every
action is written to the audit trail with your agent identity.

crawl_site and run_pipeline are long-running and run in a subprocess. Every tool
returns a structured result and reports failures as {"error", "error_type"}
rather than raising. The database is migrated automatically on first use.
"""

mcp = FastMCP("pdfscan", instructions=_INSTRUCTIONS)

# Register every handler; FastMCP uses each function's name + docstring as the
# tool name + description.
for _handler in handlers.TOOLS:
    mcp.tool()(_handler)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
