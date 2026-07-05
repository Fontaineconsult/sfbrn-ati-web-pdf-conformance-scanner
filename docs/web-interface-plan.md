# Web Interface Plan — PM & Remediator Access Without the CLI

> **Status: implemented (2026-07-05).** `pdfscan serve` ships W1 + W2 + the
> core W3 actions described below: email-login sessions, board/docs/doc-detail/
> outreach/approvals pages, the worker claim → checklist → upload → block flow,
> QA pass/fail, admin-gated triage/assignment/advance/recheck/outreach/approval
> actions, and a free JSON API at `/api/*`. Deviations from this plan: plain
> HTML forms instead of htmx (fewer moving parts; htmx can be layered on
> later), and W4 (burndown chart) not yet built. Screenshots in
> `docs/images/web_*.png`; tests in `tests/unit/test_web.py`.

**Problem:** the project manager and remediators will not use the CLI or MCP.
They need browser-level access to the lifecycle: the PM needs the board, the
queue, outreach status, and approvals; remediators need "give me my next task,
show me the checklist, take my fixed file."

## 1. What already exists (no server required)

These artifacts work today and cover the *read-only* half of the need:

| Artifact | Audience | How it's produced |
|---|---|---|
| **HTML report** (`pdfscan export html <site> --out r.html`) | PM, owners, leadership | self-contained, status-demarcated page; `--with-files` adds a folder of the needs-remediation PDFs with per-row links — open from disk or a shared drive, zero infrastructure |
| **Excel export** (`export excel`) | PM | one row per unique PDF with classification, violations, references, owner, responsible people — pivot-table ready |
| **CSV / JSON exports** | integrations, ticketing imports | same columns |
| **Vendor bundle** (`vendor bundle --out DIR`) | external vendors | folder of files + `manifest.csv` |
| **Outreach drafts** | document owners | rendered email text; owners only ever see email |
| **Session workspace on a shared drive** | everyone | the whole workspace (db, exports, remediation copies) is relocatable — put it on a network share and the HTML/Excel artifacts are one link away |

What these *cannot* do: claim a task, answer a checklist, upload a fixed file,
pass QA, log an outreach reply, approve an agent action. Those are writes, and
writes need a server.

## 2. Why a web server is nearly free here

- `ScannerService` methods already return plain dicts (built for MCP) — every
  screen's data source exists: `document_board`, `list_documents`,
  `show_document` (card + audit trail), `task_card`, `qa_next`,
  `outreach_due`, `list_approvals`, `session_overview`.
- Every mutation is already a facade method with identity parameters
  (`by=email`, `actor=`, `reviewer=`) and validation that cannot be bypassed:
  transition legality, scanner-only states, QA ≠ worker, approval whitelist.
  A web handler is ~5 lines per endpoint.
- SQLite in WAL mode (already enabled) is fine for a team of this size —
  many readers, short writes.
- veraPDF is vendored on the host, so the **upload-and-verify** worker flow
  (`verify_task_file`) works server-side with no new tooling.
- The one thing the web layer should NOT do in v1: run crawls/verifies
  (long-running, reactor constraints). Scanning stays with the architect via
  CLI/agent; the web serves the human workflow around it.

## 3. Recommended stack

**FastAPI + Jinja2 templates + htmx, served by uvicorn, started with
`pdfscan serve`.** Rationale:

- Server-rendered HTML + htmx = no JS build chain, no SPA framework, tiny
  surface for lightly trained users, trivially maintainable by one architect.
- FastAPI gives request validation and an automatic **JSON API for free** at
  `/api/*` (the same handlers), which becomes the integration point for
  anything later (Power BI, ticketing, a future SPA) — and OpenAPI docs at
  `/docs` with zero extra work.
- New optional dependency group: `web = ["fastapi", "uvicorn", "jinja2",
  "python-multipart"]` (multipart = file upload for task verify).
- Single process, one command: `pdfscan serve --host 0.0.0.0 --port 8787`.
  Deploy = run it on the machine that owns the session workspace (or a small
  VM); campus users hit `http://scanner.dept.sfsu.edu:8787`.

**Identity (v1):** a login page that asks for your **email** (matched against
`person` records) and sets a signed cookie. No passwords — this is an
intranet tool where the audit trail (every action logged with that email)
matters more than authentication strength. Roles derive from data we already
have: architect emails from a `web.admins` list in settings.yaml; QA/workers
are any person; managers via `is_manager`. **v2:** put it behind campus SSO
(Shibboleth/CAS reverse proxy) and read `REMOTE_USER` — the app just trusts a
header, so no code churn.

## 4. Screens (phased)

### Phase W1 — read-only dashboard (pure GET, zero risk)
- **/board** — status columns per site (from `document_board`), session totals
- **/docs** — priority-ordered queue with filters (status/assignee/site)
- **/docs/{id}** — the document card: signals, checklist state, linked
  outreach threads, full audit history
- **/outreach** — threads + the due list
- **/approvals** — pending agent actions
- **/report** — link out to the latest HTML/Excel exports

### Phase W2 — the remediator & QA portal (the highest-value writes)
- **My queue**: big "Get my next task" button → `claim_next(email)`; the task
  card with a download link to the saved copy
- **Checklist**: tap yes/no/N.A. per item → `answer_checklist`
- **Upload fixed file** → server runs `verify_task_file` → PASS/FAIL with the
  classifier's reason shown; **Blocked** button with a reason box
- **QA screen**: next reviewable card (four-eyes enforced by the facade),
  Pass/Fail buttons
- This makes a remediator's entire world: log in → next → checklist → upload
  → done. No CLI concepts at all.

### Phase W3 — the PM cockpit (architect-level writes)
- Triage wizard as a web form (same question order as the CLI wizard)
- Assignment/due-date/tier editing (`set_document`)
- Outreach: draft (rendered preview), mark sent, log replies, escalate,
  due-list with one-click reminders
- Approvals: approve/reject buttons (identity = logged-in email)
- Recheck button per site (it's bounded and fast — safe to expose)

### Phase W4 (optional) — polish
- Burndown/trend chart from the `event` table (it already timestamps every
  status change — progress-over-time is one GROUP BY away)
- Read-only public status page for leadership (the Siteimprove "one score"
  pattern)

## 5. Guardrails that carry over automatically

Because everything routes through the facade: illegal transitions 400, QA on
your own work 400, scanner-only states unreachable, agent approvals still
require an architect identity, and **every click lands in the `event` table**
with `human:<email>` — the web UI strengthens the audit trail rather than
weakening it. The only genuinely new attack surface is the file upload, which
is bounded: uploads go to the scratch dir, are fed to veraPDF/pikepdf only,
and are never served back.

## 6. Sizing

W1 is a day of work (templates over existing dicts). W2 is the meat (upload
flow + session identity) — a few days. W3 mostly reuses W2 machinery. Nothing
requires schema changes; `serve` is one new CLI command and one optional
dependency group.
