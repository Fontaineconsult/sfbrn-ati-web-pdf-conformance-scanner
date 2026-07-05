"""Regenerate the README lifecycle screenshots (docs/images/*.svg).

Drives a full demo through the REAL CLI against a throwaway SQLite workspace;
only the outward edges are stubbed (veraPDF JVM, HTTP), so every screenshot is
genuine command output. Run after changing any command's output:

    python scripts/make_readme_screenshots.py

The demo workspace is created under a temp dir and can be deleted freely.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

SCRATCH = Path(tempfile.mkdtemp(prefix="pdfscan_readme_demo_"))
REPO = Path(__file__).resolve().parents[1]
IMAGES = REPO / "docs" / "images"

os.environ["PDFSCAN_SESSIONS_FILE"] = str(SCRATCH / "sessions.yaml")
os.environ["PDFSCAN_OUTPUT_ROOT"] = str(SCRATCH / "ws")
os.environ["PDFSCAN_DB_PATH"] = str(SCRATCH / "ws" / "data" / "pdfscan.db")
os.environ["PDFSCAN_ME"] = "alice@sfsu.edu"

from typer.testing import CliRunner  # noqa: E402

from pdfscan.cli.app import app  # noqa: E402
from pdfscan.config import load_settings  # noqa: E402
from pdfscan.db import migrate, session  # noqa: E402
from pdfscan.db.repositories import PdfRepository, ReportRepository, SiteRepository  # noqa: E402
from pdfscan.models import DiscoveredPdf, PdfReport, ReportRule  # noqa: E402
from pdfscan.pdf.verapdf import VeraSummary  # noqa: E402
from pdfscan.service import ScannerService  # noqa: E402

runner = CliRunner()
SHOTS: dict[str, list[tuple[str, str]]] = {}


def run(shot: str, cmd: list[str], input: str | None = None, label: str | None = None):
    res = runner.invoke(app, cmd, input=input)
    display = label or ("pdfscan " + " ".join(cmd))
    SHOTS.setdefault(shot, []).append((display, res.output.rstrip()))
    if res.exit_code not in (0, 1):
        print(f"WARN {cmd} exit={res.exit_code}\n{res.output}", file=sys.stderr)
    return res


# ------------------------------------------------------------------ seed data
def seed():
    settings = load_settings()
    with session(settings.db_path) as conn:
        migrate(conn)
    svc = ScannerService(settings)
    svc.add_site("hr", ["https://hr.sfsu.edu"], scope="host")
    svc.add_owner("hr-web", label="HR Web Content Group")
    svc.add_person("e1001", "Ana Flores", email="aflores@sfsu.edu")
    svc.add_person("e1002", "Marcus Webb", email="mwebb@sfsu.edu", is_manager=True)
    svc.assign_person("e1001", "hr-web")
    svc.assign_person("e1002", "hr-web")
    svc.set_site_owner("hr", "hr-web")

    with session(settings.db_path) as conn:
        sid = SiteRepository(conn).get_by_name("hr").id
        pdfs = PdfRepository(conn)
        reports = ReportRepository(conn)

        def doc(url, parents, h=None, **rep):
            for p in parents:
                pid = pdfs.upsert(DiscoveredPdf(url, p, sid))
            if h:
                pdfs_rows = [r for r in pdfs.list_by_site(sid) if r.pdf_url == url]
                display = rf"D:\PDF Scans\audit\remediation\hr\{h[2:]}9f2c41d8.pdf"
                for r in pdfs_rows:
                    pdfs.set_verified(r.id, h, display)
                reports.upsert(PdfReport(pdf_hash=h, **rep))
            return pid

        base = "https://hr.sfsu.edu"
        # 1. interactive benefits form, linked from 3 pages -- the hero document
        doc(f"{base}/benefits/enrollment-form.pdf",
            [f"{base}/benefits", f"{base}/", f"{base}/new-employees"],
            h="h_form", violations=6, failed_checks=14, tagged=True, has_form=True,
            title_set=True, language_set=False, page_count=4)
        reports.replace_rules("h_form", [
            ReportRule("7.18.1", "1", "failed", 8, "PDF/UA-1", "Form field lacks a name/label"),
            ReportRule("7.1", "9", "failed", 4, "PDF/UA-1", "Natural language undetermined"),
            ReportRule("7.18.5", "2", "failed", 2, "PDF/UA-1", "Widget missing contents entry"),
        ])
        # 2. scanned policy manual (image-only)
        doc(f"{base}/policies/leave-policy-1998.pdf", [f"{base}/policies"],
            h="h_scan", violations=3, failed_checks=3, tagged=False, image_only=True,
            page_count=22)
        # 3. clean passing handbook
        doc(f"{base}/handbook/employee-handbook-2026.pdf", [f"{base}/handbook"],
            h="h_ok", violations=0, failed_checks=0, tagged=True, title_set=True,
            language_set=True, page_count=48)
        # 4. dead link
        doc(f"{base}/news/old-newsletter.pdf", [f"{base}/news"])
        dead = [r for r in pdfs.list_by_site(sid) if "newsletter" in r.pdf_url][0]
        pdfs.set_404(dead.id, True, False)
        # 5. archive candidate: /archive/ path, first seen 2019
        doc(f"{base}/archive/holiday-schedule-2015.pdf", [f"{base}/archive"],
            h="h_old", violations=9, failed_checks=21, tagged=False, page_count=2)
        conn.execute(
            "UPDATE pdf_files SET scanned_at='2019-03-12 09:00:00' WHERE pdf_url LIKE '%holiday%'"
        )
        conn.execute(
            "UPDATE pdf_files SET archived=1 WHERE pdf_url LIKE '%holiday%'"
        )
        # store file for vendor/worker realism
        (SCRATCH / "store").mkdir(parents=True, exist_ok=True)
        for h in ("h_form", "h_scan", "h_ok", "h_old"):
            (SCRATCH / "store" / f"{h}.pdf").write_bytes(b"%PDF-1.7 demo " + h.encode())
    return svc


# ------------------------------------------------------------------ stubs
GOOD = VeraSummary(violations=0, failed_checks=0, tagged=True, image_only=False)


BAD = VeraSummary(violations=3, failed_checks=3, tagged=False, image_only=True)


def fake_verify_file(path, settings, cmd, ignore):
    content = Path(path).read_bytes()
    if b"republished" in content:  # the fixed form went live
        row = {
            "violations": 0, "failed_checks": 0, "tagged": True, "image_only": False,
            "text_type": "text", "title_set": True, "language_set": True,
            "page_count": 4, "has_form": False, "complex_graphic": False,
            "has_table": False, "file_hash": "h_form_fixed",
        }
        return "h_form_fixed", GOOD, [], None, row
    # anything else: still the old scanned file (hash matches the stored one)
    row = {
        "violations": 3, "failed_checks": 3, "tagged": False, "image_only": True,
        "text_type": None, "title_set": False, "language_set": False,
        "page_count": 22, "has_form": False, "complex_graphic": False,
        "has_table": False, "file_hash": "h_scan",
    }
    return "h_scan", BAD, [], None, row


def fake_download(url, dest, timeout=30, **kw):
    if "enrollment-form" in url:
        Path(dest).write_bytes(b"%PDF-1.7 republished accessible form")
    else:  # owner hasn't replaced the scanned manual yet
        Path(dest).write_bytes(b"%PDF-1.7 demo h_scan")
    return dest


def main():
    import pdfscan.lifecycle.recheck as recheck_mod
    import pdfscan.pdf.download as download_mod
    import pdfscan.pdf.verify as verify_mod

    seed()

    # ---- stage 1: discover/verify view
    run("s1_status", ["doc", "sync", "hr"])
    run("s1_status", ["doc", "list", "hr"])

    # ---- stage 2: triage
    run("s2_triage", ["triage", "hr", "--auto"], input="y\n")
    # wizard on the top-priority doc (the form): in use, static, keep as PDF -> remediate
    run("s2_triage", ["triage", "hr", "--limit", "1"],
        input="y\nn\nn\nn\nn\nn\nr\nfix field labels + language in Acrobat\n")
    # scanned manual: image-only from a lost source -> owner must fix at source
    svc = ScannerService(load_settings())
    for d in svc.list_documents("hr", needs_triage=True):
        svc.triage_document(
            d["id"], "fix_at_source",
            reason="scanned original; owner must re-export from the source document",
            actor="human:dan",
        )
    run("s2_board", ["doc", "board", "hr"])

    # ---- stage 3: worker
    run("s3_worker", ["next", "--me", "alice@sfsu.edu"])
    claimed = [d for d in svc.list_documents("hr", status="in_progress")][0]
    did = str(claimed["id"])
    yes = "y\n" * 12
    run("s3_worker", ["check", did], input=yes)

    # machine gate with stubbed veraPDF
    orig_vf, orig_cmd = verify_mod.verify_file, ScannerService._verapdf_cmd
    fixed = SCRATCH / "store" / "enrollment-form-FIXED.pdf"
    fixed.write_bytes(b"%PDF-1.7 republished accessible form")
    verify_mod.verify_file = fake_verify_file
    ScannerService._verapdf_cmd = lambda self: "verapdf"
    try:
        run("s3_verify", ["task", "verify", did, "--file", str(fixed),
                          "--me", "alice@sfsu.edu"],
            label=f"pdfscan task verify {did} --file enrollment-form-FIXED.pdf")
        # ---- stage 4: QA
        run("s4_qa", ["qa", "next", "--me", "bob@sfsu.edu"])
        run("s4_qa", ["qa", "pass", did, "--me", "bob@sfsu.edu"])
        run("s4_qa", ["doc", "advance", did, "awaiting_republish",
                      "--reason", "sent to web team for publishing"])

        # ---- stage 5: outreach (scanned manual -> owner must fix source)
        scan_doc = [d for d in svc.list_documents("hr") if "leave-policy" in d["pdf_url"]][0]
        run("s5_outreach", ["outreach", "draft", "replace_request", "--site", "hr",
                            "--docs", str(scan_doc["id"])])
        run("s5_send", ["outreach", "send", "1"])
        run("s5_send", ["outreach", "log", "1",
                        "Ana replied: source doc found, will re-export next week",
                        "--next", "7"])
        run("s5_send", ["outreach", "list"])

        # ---- stage 6: recheck (form republished; newsletter gone; manual unchanged)
        recheck_mod.head_status = lambda url, timeout=30, session=None: 404
        download_mod.download_to_file = fake_download
        run("s6_recheck", ["recheck", "hr"])
    finally:
        verify_mod.verify_file = orig_vf
        ScannerService._verapdf_cmd = orig_cmd

    # ---- agent gate: stage a send via MCP handlers, approve via CLI
    from pdfscan.mcp import handlers
    handlers.reset_state()
    draft = handlers.outreach_draft("reminder", site="hr")
    staged = handlers.request_outreach_send(draft["message_id"])
    SHOTS.setdefault("s7_agent", []).append((
        "# an AI agent (via MCP) drafted message "
        f"#{draft['message_id']} and requested to send it",
        f'>>> request_outreach_send({draft["message_id"]})\n'
        f'{{"approval_id": {staged["approval_id"]}, "status": "pending",\n'
        f' "note": "staged for human approval: pdfscan approvals approve {staged["approval_id"]}"}}',
    ))
    run("s7_agent", ["approvals", "list"])
    run("s7_agent", ["approvals", "approve", str(staged["approval_id"]),
                     "--note", "reviewed, ok to send"])

    # ---- final board + audit log
    run("s8_final", ["doc", "board", "hr"])
    run("s8_final", ["doc", "show", did], label=f"pdfscan doc show {did}   (audit history excerpt)")

    render()


def render():
    from rich.console import Console
    from rich.text import Text

    IMAGES.mkdir(parents=True, exist_ok=True)
    titles = {
        "s1_status": "1 - discover + verify -> lifecycle documents",
        "s2_triage": "2 - triage: auto rules + guided decision tree",
        "s2_board": "2b - the board after triage",
        "s3_worker": "3 - worker: claim a task card + acceptance checklist",
        "s3_verify": "3b - the machine gate",
        "s4_qa": "4 - QA: four-eyes review",
        "s6_recheck": "6 - recheck: the scanner confirms human work",
        "s5_outreach": "5 - outreach: draft to the responsible owner",
        "s5_send": "5b - chase list mechanics",
        "s7_agent": "7 - AI agent staging + human approval gate",
        "s8_final": "8 - the board at the end + audit trail",
    }
    for shot, entries in SHOTS.items():
        console = Console(record=True, width=104, force_terminal=True,
                          highlight=False, soft_wrap=False)
        for i, (cmd, out) in enumerate(entries):
            if i:
                console.print()
            if cmd.startswith("#") or cmd.startswith(">>>"):
                console.print(Text(cmd, style="dim italic"))
            else:
                console.print(Text("$ ", style="bold green") + Text(cmd, style="bold white"))
            if out:
                body = out
                lines = body.splitlines()
                if len(lines) > 46:
                    body = "\n".join(lines[:46]) + "\n  ..."
                console.print(Text(body))
        svg = console.export_svg(title=f"pdfscan · {titles.get(shot, shot)}")
        (IMAGES / f"{shot}.svg").write_text(svg, encoding="utf-8")
        print("wrote", IMAGES / f"{shot}.svg")


if __name__ == "__main__":
    main()
