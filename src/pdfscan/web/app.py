"""FastAPI application: routes are ~5-line wrappers over ScannerService.

Identity: an email login matched against the ``person`` table (plus the
``web.admins`` list in settings) stored in a signed session cookie. Roles:
any known person may work/QA; admins additionally triage, assign, run
outreach actions, resolve approvals, and trigger rechecks. Auth strength is
deliberately modest (intranet tool) -- the audit trail carries the identity on
every action, which is what compliance actually needs. Front with an SSO
reverse proxy for real authentication.
"""

from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from pdfscan.config import Settings
from pdfscan.db import session as db_session
from pdfscan.db.repositories import PersonRepository
from pdfscan.service import ScannerError, ScannerService

_HERE = Path(__file__).parent


def create_app(settings: Settings) -> FastAPI:
    svc = ScannerService(settings)
    templates = Jinja2Templates(directory=str(_HERE / "templates"))
    app = FastAPI(title="pdfscan", docs_url="/api/docs", openapi_url="/api/openapi.json")
    secret = str(settings.get("web.secret") or "") or secrets.token_hex(32)
    app.add_middleware(SessionMiddleware, secret_key=secret, same_site="lax")
    app.mount("/static", StaticFiles(directory=str(_HERE / "static")), name="static")

    admins = {str(a).lower() for a in (settings.get("web.admins") or [])}

    # -- helpers -----------------------------------------------------------------
    def user(request: Request) -> dict | None:
        email = request.session.get("email")
        if not email:
            return None
        return {
            "email": email,
            "name": request.session.get("name") or email,
            "is_admin": email.lower() in admins,
        }

    def flash(request: Request, message: str, kind: str = "info") -> None:
        request.session.setdefault("flashes", []).append({"m": message, "k": kind})

    def render(request: Request, template: str, **ctx) -> HTMLResponse:
        flashes = request.session.pop("flashes", [])
        return templates.TemplateResponse(
            request, template, {"user": user(request), "flashes": flashes, **ctx}
        )

    def require_user(request: Request) -> dict:
        u = user(request)
        if u is None:
            raise _Redirect("/login")
        return u

    def require_admin(request: Request) -> dict:
        u = require_user(request)
        if not u["is_admin"]:
            flash(request, "That action needs an architect (web.admins) account.", "error")
            raise _Redirect("/board")
        return u

    class _Redirect(Exception):
        def __init__(self, to: str):
            self.to = to

    @app.exception_handler(_Redirect)
    async def _redirect_handler(request: Request, exc: _Redirect):
        return RedirectResponse(exc.to, status_code=303)

    @app.exception_handler(ScannerError)
    async def _scanner_error_handler(request: Request, exc: ScannerError):
        flash(request, str(exc), "error")
        return RedirectResponse(request.headers.get("referer") or "/board", status_code=303)

    def back(request: Request, fallback: str = "/board") -> RedirectResponse:
        return RedirectResponse(request.headers.get("referer") or fallback, status_code=303)

    # -- auth ---------------------------------------------------------------------
    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return render(request, "login.html")

    @app.post("/login")
    def login(request: Request, email: str = Form(...)):
        email = email.strip().lower()
        with db_session(settings.db_path) as conn:
            person = PersonRepository(conn).get_by_email(email)
        if person is None and email not in admins:
            flash(request, "Unknown email — ask the architect to add you "
                           "(pdfscan person add ... --email).", "error")
            return RedirectResponse("/login", status_code=303)
        request.session["email"] = email
        request.session["name"] = person.full_name if person else email
        return RedirectResponse("/board", status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # -- W1: read-only dashboard ----------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return RedirectResponse("/board", status_code=303)

    @app.get("/board", response_class=HTMLResponse)
    def board(request: Request, u: dict = Depends(require_user)):
        overview = svc.session_overview()
        boards = {s["site"]: svc.document_board(s["site"]) for s in overview["sites"]}
        return render(request, "board.html", overview=overview, boards=boards,
                      total=svc.document_board(None))

    @app.get("/docs", response_class=HTMLResponse)
    def docs_list(
        request: Request,
        site: str | None = None,
        status: str | None = None,
        assignee: str | None = None,
        needs_triage: bool = False,
        u: dict = Depends(require_user),
    ):
        docs = svc.list_documents(
            site or None, status=status or None, assignee=assignee or None,
            needs_triage=needs_triage,
        )
        sites = [s["name"] for s in svc.list_sites()]
        return render(request, "docs.html", docs=docs, sites=sites,
                      f_site=site or "", f_status=status or "",
                      f_assignee=assignee or "", f_triage=needs_triage)

    @app.get("/docs/{doc_id}", response_class=HTMLResponse)
    def doc_detail(request: Request, doc_id: int, u: dict = Depends(require_user)):
        card = svc.task_card(doc_id)
        return render(request, "doc_detail.html", d=card)

    @app.get("/outreach", response_class=HTMLResponse)
    def outreach(request: Request, u: dict = Depends(require_user)):
        return render(request, "outreach.html",
                      due=svc.outreach_due(), threads=svc.outreach_list())

    @app.get("/outreach/{thread_id}", response_class=HTMLResponse)
    def outreach_detail(request: Request, thread_id: int, u: dict = Depends(require_user)):
        return render(request, "outreach_detail.html", t=svc.outreach_show(thread_id))

    @app.get("/approvals", response_class=HTMLResponse)
    def approvals(request: Request, u: dict = Depends(require_user)):
        return render(request, "approvals.html",
                      pending=svc.list_approvals("pending"),
                      resolved=[a for a in svc.list_approvals()
                                if a["status"] != "pending"][-10:])

    # -- W2: worker portal ------------------------------------------------------------
    @app.get("/work", response_class=HTMLResponse)
    def work(request: Request, u: dict = Depends(require_user)):
        mine = svc.list_documents(None, assignee=u["email"])
        active = [d for d in mine if d["status"] in
                  ("in_progress", "auto_check_passed", "qa_review")]
        queued = svc.list_documents(None, status="queued")
        return render(request, "work.html", active=active, queue_size=len(queued))

    @app.post("/work/claim")
    def claim(request: Request, u: dict = Depends(require_user)):
        card = svc.claim_next(u["email"])
        if card is None:
            flash(request, "The queue is empty. Nice.", "info")
            return RedirectResponse("/work", status_code=303)
        flash(request, f"Task #{card['id']} is yours.", "ok")
        return RedirectResponse(f"/docs/{card['id']}", status_code=303)

    @app.post("/docs/{doc_id}/checklist")
    def checklist(request: Request, doc_id: int, step_no: int = Form(...),
                  answer: str = Form(...), u: dict = Depends(require_user)):
        res = svc.answer_checklist(doc_id, step_no, answer, by=u["email"])
        if res["gate"]["complete"]:
            flash(request, "Checklist complete.", "ok")
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    @app.post("/docs/{doc_id}/upload")
    async def upload(request: Request, doc_id: int, file: UploadFile,
                     u: dict = Depends(require_user)):
        temp_dir = settings.temp_dir
        temp_dir.mkdir(parents=True, exist_ok=True)
        dest = temp_dir / f"upload_{doc_id}_{secrets.token_hex(4)}.pdf"
        try:
            dest.write_bytes(await file.read())
            res = svc.verify_task_file(doc_id, dest, by=u["email"])
        finally:
            dest.unlink(missing_ok=True)
        if res["passed"]:
            flash(request, f"PASS — {res['reason']}. Status: {res['status']}.", "ok")
        else:
            flash(request, f"FAIL — {res['label']}: {res['reason']} "
                           f"(violations={res['violations']}). Keep working.", "error")
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    @app.post("/docs/{doc_id}/block")
    def block(request: Request, doc_id: int, reason: str = Form(...),
              u: dict = Depends(require_user)):
        svc.block_task(doc_id, reason=reason, by=u["email"])
        flash(request, f"#{doc_id} returned to the queue.", "info")
        return RedirectResponse("/work", status_code=303)

    @app.get("/qa", response_class=HTMLResponse)
    def qa(request: Request, u: dict = Depends(require_user)):
        return render(request, "qa.html", card=svc.qa_next(u["email"]))

    @app.post("/docs/{doc_id}/qa")
    def qa_verdict(request: Request, doc_id: int, verdict: str = Form(...),
                   reason: str = Form(""), u: dict = Depends(require_user)):
        res = svc.qa_review(doc_id, reviewer=u["email"],
                            passed=verdict == "pass", reason=reason or None)
        flash(request, f"#{doc_id} → {res['status']}.", "ok")
        return RedirectResponse("/qa", status_code=303)

    # -- W3: PM actions (admin-gated) ---------------------------------------------------
    @app.post("/docs/{doc_id}/triage")
    def triage(request: Request, doc_id: int, disposition: str = Form(...),
               reason: str = Form(""), u: dict = Depends(require_admin)):
        svc.triage_document(doc_id, disposition, reason=reason or None,
                            actor=f"human:{u['email']}")
        flash(request, f"#{doc_id} triaged: {disposition}.", "ok")
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    @app.post("/docs/{doc_id}/set")
    def doc_set(request: Request, doc_id: int, assignee_email: str = Form(""),
                due_date: str = Form(""), effort_tier: str = Form(""),
                route: str = Form(""), u: dict = Depends(require_admin)):
        fields = {k: v for k, v in {
            "assignee_email": assignee_email, "due_date": due_date,
            "effort_tier": effort_tier, "route": route,
        }.items() if v}
        if fields:
            res = svc.set_document(doc_id, actor=f"human:{u['email']}", **fields)
            if res.get("warning"):
                flash(request, res["warning"], "error")
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    @app.post("/docs/{doc_id}/advance")
    def advance(request: Request, doc_id: int, to_status: str = Form(...),
                reason: str = Form(""), u: dict = Depends(require_admin)):
        svc.advance_document(doc_id, to_status, reason=reason or None,
                             actor=f"human:{u['email']}")
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    @app.post("/sites/{name}/recheck")
    def recheck(request: Request, name: str, u: dict = Depends(require_admin)):
        counts = svc.recheck(name)
        flash(request, f"Rechecked {counts['checked']}: "
                       f"live={counts['confirmed_live']} removed={counts['confirmed_removed']} "
                       f"still_failing={counts['still_failing']} unchanged={counts['unchanged']}",
              "ok")
        return RedirectResponse("/board", status_code=303)

    @app.post("/outreach/draft")
    def outreach_draft(request: Request, template: str = Form(...),
                       site: str = Form(""), person: str = Form(""),
                       doc_ids: str = Form(""), u: dict = Depends(require_admin)):
        ids = [int(x) for x in doc_ids.replace(" ", "").split(",") if x] or None
        res = svc.outreach_draft(template, site=site or None, person=person or None,
                                 doc_ids=ids, actor=f"human:{u['email']}")
        flash(request, f"Draft #{res['message_id']} to {res['recipient']} created.", "ok")
        return RedirectResponse(f"/outreach/{res['thread_id']}", status_code=303)

    @app.post("/outreach/{thread_id}/send/{message_id}")
    def outreach_send(request: Request, thread_id: int, message_id: int,
                      u: dict = Depends(require_admin)):
        res = svc.outreach_send(message_id, actor=f"human:{u['email']}")
        flash(request, f"Logged as sent; follow up by {res['respond_by']}.", "ok")
        return RedirectResponse(f"/outreach/{thread_id}", status_code=303)

    @app.post("/outreach/{thread_id}/log")
    def outreach_log(request: Request, thread_id: int, note: str = Form(...),
                     next_days: str = Form(""), close: bool = Form(False),
                     u: dict = Depends(require_admin)):
        svc.outreach_log(thread_id, note,
                         next_days=int(next_days) if next_days else None,
                         close=close, actor=f"human:{u['email']}")
        return RedirectResponse(f"/outreach/{thread_id}", status_code=303)

    @app.post("/outreach/{thread_id}/escalate")
    def outreach_escalate(request: Request, thread_id: int,
                          u: dict = Depends(require_admin)):
        res = svc.outreach_escalate(thread_id, actor=f"human:{u['email']}")
        flash(request, f"Escalated to {res['recipient']} (level "
                       f"{res['escalation_level']}); draft staged.", "ok")
        return RedirectResponse(f"/outreach/{thread_id}", status_code=303)

    @app.post("/approvals/{approval_id}")
    def resolve_approval(request: Request, approval_id: int, verdict: str = Form(...),
                         note: str = Form(""), u: dict = Depends(require_admin)):
        res = svc.resolve_approval(approval_id, approve=verdict == "approve",
                                   resolved_by=u["email"], note=note or None)
        flash(request, f"Approval #{approval_id}: {res['status']}.", "ok")
        return RedirectResponse("/approvals", status_code=303)

    return app
