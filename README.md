# pdfscan — Website PDF Accessibility Scanner & Remediation Lifecycle

Crawl any website for PDFs, verify their accessibility (**PDF/UA**, ISO 14289)
with a bundled **veraPDF** — then run the *entire remediation lifecycle* on what
you find: triage every document through an ADA Title II decision tree, feed a
work queue simple enough for lightly trained workers, gate their output with
machine checks and four-eyes QA, chase document owners with a built-in
outreach CRM, and let the **scanner itself confirm** that every fix, removal,
and replacement actually happened on the live site.

A generalized rebuild of the SF State PDF website scanner: one config-driven
Scrapy spider, pluggable resolvers (Box.com first), scrapy-playwright for
JS-rendered sites, SQLite persistence, CSV / Excel / JSON / HTML reports. One
core (`pdfscan.service.ScannerService`) drives three identical surfaces: the
**CLI**, a **58-tool MCP server** for AI agents, and a **Skill**.

---

## The lifecycle at a glance

```mermaid
flowchart LR
    A[crawl] --> B[verify]
    B --> C{triage}
    C -->|remediate / convert / rebuild| D[work queue]
    C -->|fix at source / remove| E[owner outreach]
    C -->|archive-exempt| F[archive]
    C -->|already accessible| G[compliant]
    D --> H[machine gate + QA]
    H --> I[republish]
    I --> J[recheck]
    E --> J
    F -.hash drift voids exemption.-> C
    J -->|scanner confirms| K[confirmed_live / confirmed_removed]
```

**The one rule that holds it together:** a human or AI can *claim* anything,
but the terminal states — `verified`, `compliant`, `confirmed_live`,
`confirmed_removed` — can only be entered by **scanner evidence**. A removal is
confirmed when the URL actually 404s. A remediation is confirmed when the live
file downloads, hashes, and passes veraPDF. An archive exemption survives only
while the file's content hash never changes. Commercial tools stop at
"download your fixed PDF and republish it yourself"; pdfscan closes the loop.

Every consequential act — status change, triage decision, checklist answer,
QA verdict, outreach touch, agent request, human approval — is written to an
**append-only audit trail** with who (`scanner` / `human:<email>` /
`agent:<name>`), what, and why. That trail *is* your compliance record.

### Who does what

| Role | Surface | Responsibility |
|---|---|---|
| **Architect** (you) | full CLI | scans, triage decisions, assignments, approvals, outreach |
| **Worker** (lightly trained) | 4 commands: `next`, `check`, `task verify`, `task block` | fix documents against a guided checklist |
| **QA reviewer** | 3 commands: `qa next`, `qa pass`, `qa fail` | four-eyes review (never their own work) |
| **Document owners** | email (via outreach) | fix sources, replace or remove their files |
| **AI agent** | MCP (58 tools) | everything above *except* sending outreach and bulk changes, which it stages for your approval |
| **The scanner** | `crawl` / `verify` / `recheck` | the only authority on "done" |

---

## Requirements

- **Python ≥ 3.12** (developed on 3.14)
- **Java 8+** on `PATH` (veraPDF is a Java application)
- **Internet access on first run** (to download veraPDF and, for JS crawls, Chromium)

## Install

```powershell
# from the repo root, with the project venv active
python -m pip install -e ".[dev]"
python -m playwright install chromium     # only needed for --render (JS) crawls
```

`pip install` puts two commands on your PATH: `pdfscan` (the CLI) and
`pdfscan-mcp` (the MCP server).

## Getting started

The fast path — one guided command stands up a ready-to-scan workspace:

```powershell
pdfscan init
```

It asks for a **session name** and **workspace folder**, creates + activates the
session and its database, checks Java/veraPDF (offering to install veraPDF),
and prompts you to add sites. Non-interactive form:

```powershell
pdfscan init audit --root "D:/PDF Scans/audit" --label "Q2 audit" `
  --site hr=https://hr.sfsu.edu --site news=https://news.example -y
```

Manual path:

```powershell
pdfscan db init                      # create the SQLite database
pdfscan doctor                       # confirm Java / veraPDF / Chromium
pdfscan site add hr --seed https://hr.sfsu.edu --scope host
pdfscan run hr --export html         # crawl -> verify -> archive -> export
```

---

# The web UI — for the people who will never open a terminal

The project manager and the remediators work in a browser. `pdfscan serve`
(install with `pip install -e ".[web]"`) runs a lightweight single-process web
app — the **fourth thin adapter** over the same core, so every rule (state
machine, four-eyes QA, scanner-only states, approvals, audit trail) holds
identically:

```powershell
pip install -e ".[web]"
pdfscan serve --host 0.0.0.0 --port 8787
```

Sign-in is by work email, matched against the `person` roster; emails listed
under `web.admins` in `settings.yaml` get the architect surface (triage,
assignments, outreach, approvals, recheck). Every click is recorded in the
audit trail under that identity. For real authentication, front it with your
SSO reverse proxy.

**The PM's board** — lifecycle columns, per-site coverage, one-click recheck:

![web board](docs/images/web_board.png)

**The worker's task page** — checklist with tap-to-answer buttons, the
upload-and-verify machine gate, and a "return to queue" escape hatch; the
worker's whole world is *My Work → claim → checklist → upload*:

![web task card](docs/images/web_doc_detail.png)

**Outreach threads** — the sent message, the owner's reply, the follow-up
clock, and one-button escalation to a manager:

![web outreach](docs/images/web_outreach.png)

**The approvals queue** — actions staged by the AI agent, waiting for a human
verdict (approve executes under your identity):

![web approvals](docs/images/web_approvals.png)

A JSON API mirrors the pages at `/api/*` (OpenAPI docs at `/api/docs`) for
future integrations. Long-running scans stay with the architect (CLI/agent);
the web serves the humans around the scan.

---

# The lifecycle, end to end

What follows is a real session (a demo HR site with five documents), captured
directly from the terminal.

## 1 — Discover & verify

`crawl` walks the site (scoped to host/subdomain/domain/path, optionally
JS-rendered) and records every PDF *reference* — the full link graph, one row
per (PDF, linking page). `verify` downloads each unique file, runs veraPDF
batched through one JVM, analyzes structure (tagged? image-only? forms?
tables?), and stores results keyed by **content hash** so identical bytes are
never verified twice.

After both, every unique PDF automatically becomes a **lifecycle document**
with a priority score. References (how many pages link the file) act as the
built-in visibility proxy — a form linked from 3 pages outranks a one-off — and
documents that already pass go straight to `compliant` without wasting anyone's
time:

![discover and verify](docs/images/s1_status.svg)

The scan surface you already know keeps working underneath: `status` for
coverage, `rules <site> <url>` for per-clause veraPDF results annotated with
the ignore policy, `failures` for crawl diagnostics (Cloudflare 403s and
friends), `export csv|json|excel|html` for shareable reports.

## 2 — Triage: decide, don't guess

Research across mature programs (U-Michigan, Ohio State, SFSU, UW, Section
508) converges on the same lesson: remediation fails when scoping is a
judgment call. So triage here is an **encoded decision tree**, walked one
question at a time:

1. *Still in active use?* No → **remove** (unused files need zero work).
2. *Content changes regularly?* → **convert_to_html** (every edit breaks PDF tagging).
3. *A form?* internal → **rebuild_form** as a web form; external gov → **keep_accommodate**.
4. *Plain text content?* → **convert_to_html**.
5. *Reference/recordkeeping only, posted before the cutoff?* → **archive_exempt**.
6. *Meaning depends on color/size/shape/position?* → **fix_at_source** (untaggable; the owner must fix the source document).
7. Otherwise → **remediate** (or **provide_alternative** / **keep_accommodate**).

`--auto` handles the mechanical cases first — dead links propose *remove*,
archive-path documents first seen before the policy cutoff propose
*archive_exempt* — staged as a batch you confirm once:

![triage](docs/images/s2_triage.svg)

Every decision records the disposition, the reason, and who decided — and
routes the document to its branch:

![board after triage](docs/images/s2_board.svg)

Archive exemptions are actively policed: the four ADA Title II conditions are
checked at triage, and if an "unmodified since archiving" file's content hash
ever drifts on a later scan, **the exemption is voided automatically** and the
document returns to the pool.

## 3 — The work queue: four commands, zero ambiguity

Workers don't triage, don't prioritize, and don't email anyone. They run
`pdfscan next --me <email>` and get a **task card**: the file, its scan
signals, and an acceptance checklist instantiated from the right **playbook**
for the document type — `forms`, `scan_ocr`, `tables`, or `standard` — chosen
automatically from the stored analysis signals:

![worker claims a task](docs/images/s3_worker.svg)

The checklist implements the federal AED COP acceptance rule: **every item
must be yes or N/A — a single "no" blocks the document from QA.** Playbook
content is a config file (`config/playbooks.yaml`), not code.

When the worker believes the file is fixed, the **machine gate** decides:
`task verify --file <edited.pdf>` runs veraPDF plus the remediation classifier
on their actual file, and only *good_to_go* passes:

![machine gate](docs/images/s3_verify.svg)

Two things happen on a pass: the report is stored under the fixed file's
content hash (so when that exact file goes live, the scanner recognizes it
instantly), and the hash is remembered as the document's `remediated_hash` for
the final confirmation step. Stuck? `task block --reason` returns the document
to the architect's queue with the reason on record.

## 4 — QA: four eyes, enforced

`qa next` shows reviewers only documents they **didn't** work on, and `qa pass`
hard-refuses a reviewer whose email matches the worker's. Pass moves the
artifact to `remediated` → hand it to the web team and mark it
`awaiting_republish`; fail sends it back to the worker with the reason in the
audit log:

![QA review](docs/images/s4_qa.svg)

## 5 — Owner outreach: a CRM for chasing humans

Half this job is getting *other people* to fix, replace, or remove their
files. The outreach system is deliberately **log-only** (no SMTP — you send
from your own mail client; the tool never emails anyone on its own):

- `outreach draft <template> --site S --docs 1,2` renders a message to the
  responsible contact — resolved automatically from the site's **owner org**
  and its people, preferring a non-manager for the first touch. Four templates
  ship (replace_request / reminder / escalation / removal_confirm), all
  customizable in `config/outreach_templates.yaml`.

![outreach draft](docs/images/s5_outreach.svg)

- `outreach send` records the touch and starts the follow-up clock
  (`outreach.follow_up_days` in policy). `outreach log` captures replies,
  calls, hallway promises. `outreach due` is the daily chase list — silence
  automatically resurfaces. `outreach escalate` climbs the ladder: it
  re-addresses the thread to a **manager** in the owner org and stages an
  escalation draft.

![chase mechanics](docs/images/s5_send.svg)

For work you outsource instead: `pdfscan vendor bundle <site> --out DIR`
packages every vendor-routed document's saved file under human-readable names
with a `manifest.csv`.

## 6 — Recheck: the scanner confirms, or it didn't happen

`pdfscan recheck <site>` is the **only** path into the terminal confirmed
states:

- Documents awaiting removal: a live HEAD returning **404** confirms
  `confirmed_removed` (and marks the link graph).
- Documents awaiting republish/replacement: the live URL is **downloaded and
  re-verified**; only a file that passes veraPDF + the classifier reaches
  `confirmed_live`. The QA-approved artifact's hash is recognized on sight.
- An owner who *says* they fixed it but didn't: a changed hash that still
  fails logs `replaced_still_failing` and the document stays put.
- Nothing changed yet: `unchanged`, check again later.

![recheck](docs/images/s6_recheck.svg)

One command, three confirmations, zero trust required. In this run: the
worker's republished form → `confirmed_live`; the dead newsletter →
`confirmed_removed`; the owner's scanned manual → still `unchanged`, so the
outreach thread keeps chasing.

## 7 — AI-agent operation: propose anything, send nothing

The MCP server (`pdfscan-mcp`) **fully mirrors the CLI** — an agent can crawl,
verify, triage, claim and work tasks, QA, draft outreach, bundle for vendors,
and recheck. Two hard limits are enforced in code, not prompts:

1. **Scanner-only states are unreachable** — `advance_document(...,
   "confirmed_live")` returns an error telling the agent to run `recheck_site`.
2. **Outward and bulk actions are two-phase** — `request_outreach_send` and
   `auto_triage(apply=true)` don't execute; they create a **pending approval**
   that a human resolves. Approving *executes the action under the human's
   identity*, with the agent's request preserved in the record. Rejection
   executes nothing and tells the agent why.

![agent gate](docs/images/s7_agent.svg)

Agent identity (`agent:mcp` by default, override with `PDFSCAN_MCP_ACTOR`) and
the authorizing human (`PDFSCAN_MCP_USER`) land on every audit event.

## 8 — Project management: the board and the trail

`doc board` is the kanban-at-a-glance; `doc list` is the priority-ordered
backlog; `doc show` is the full story of any document — every transition,
decision, checklist answer, and verdict, with actor and timestamp:

![final board and audit trail](docs/images/s8_final.svg)

At the end of this demo session: one document confirmed accessible on the live
site, one confirmed removed, one already compliant, one archived under a
policed exemption, and one sitting in an active outreach thread — nothing
"done" by assertion, everything done by evidence.

---

## The document state machine

```mermaid
stateDiagram-v2
    [*] --> discovered: crawl
    discovered --> verified: scanner (report stored)
    verified --> compliant: scanner (classifies good_to_go)
    compliant --> verified: scanner (regression)

    verified --> queued: triage remediate / convert / rebuild / alternative
    queued --> in_progress: worker claims
    in_progress --> auto_check_passed: task verify passes
    auto_check_passed --> qa_review: checklist complete
    qa_review --> remediated: QA pass (reviewer != worker)
    qa_review --> in_progress: QA fail
    remediated --> awaiting_republish: handed to web team
    awaiting_republish --> confirmed_live: scanner (recheck)

    verified --> sent_to_owner: triage fix_at_source
    sent_to_owner --> awaiting_replacement: scanner (content changed)
    awaiting_replacement --> confirmed_live: scanner (recheck passes)

    verified --> removal_requested: triage remove
    removal_requested --> confirmed_removed: scanner (HEAD 404)

    verified --> archive_pending: triage archive_exempt
    archive_pending --> archived: labeled + stored
    archived --> verified: scanner (hash drift voids exemption)

    verified --> accommodation_noted: triage keep_accommodate
```

Statuses marked "scanner" are `SCANNER_ONLY` — no CLI or MCP call can enter
them by claim. Priorities are computed at read time from
`config/policy.yaml` weights (references × visibility, violations, forms,
scans, critical flag, deadline proximity) — retune and re-rank with no rescan.

---

## Sessions & output locations

By default every output lives in the project folder. Relocate three ways
(highest precedence wins):

| Scope | How |
|---|---|
| Everything, named & remembered | a **session** (`pdfscan init` / `pdfscan session …`) |
| Everything, ad-hoc this run | `--output-root <dir>` or `PDFSCAN_OUTPUT_ROOT` |
| One output at a time | `--db` / `--export-dir` / `--storage-root` (+ matching env vars) |

A session = a named `output_root` relocating the database, saved PDF copies,
exports, and scratch. Inspect with **`pdfscan paths`**. Selection precedence:
`--session`/`--session-root` → `PDFSCAN_SESSION`/`PDFSCAN_SESSION_ROOT` → the
registry's active session → project-local. The registry lives at
`~/.pdfscan/sessions.yaml` (`PDFSCAN_SESSIONS_FILE` to override).

```powershell
pdfscan session add audit "D:/PDF Scans/audit" --use --label "Q2 audit"
pdfscan session list | show audit | use --clear
pdfscan --session audit run hr        # one-off
```

---

## Command reference

Global options (before the command): `--config PATH`, `--db PATH`,
`--session NAME`, `--session-root PATH`, `--output-root PATH`, `--export-dir PATH`,
`--storage-root PATH`, `-v/--verbose`.

### Setup & environment
| Command | What it does |
|---|---|
| `init [NAME] [--root DIR] [--label T] [--site NAME=URL ...] [-y]` | Easy-mode wizard: session + DB + tooling check + add sites |
| `doctor` / `setup-verapdf [--force]` | Check / install Java + veraPDF + Chromium |
| `serve [--host H] [--port P]` | The browser UI for PMs, remediators, and QA (needs `.[web]`) |
| `paths` / `version` | Resolved output locations / version |
| `db init` / `db migrate` / `db vacuum` | Create / migrate / compact the database |

### Sites & scanning
| Command | What it does |
|---|---|
| `site add NAME --seed URL ...` | Add/update a site (`--scope host\|subdomain\|domain\|path`, `--depth`, `--render`, `--resolver box`, `--include-offsite-pdfs`, `--obey-robots`, `--delay`, `--concurrency`, `--path-prefix`, `--storage-template`, `--owner`, `--notes`) |
| `site list` / `site show NAME` / `site remove NAME` / `site set-owner NAME [KEY]` | Manage sites |
| `crawl NAME` | Discover PDFs (`--max-pages`, `--timeout`, `--depth`, `--render`, …) |
| `verify NAME` | Download + veraPDF + analyze (`--refresh`, `--limit N` unique PDFs, `--no-save`) |
| `run NAME` | Full pipeline (`--no-crawl/-verify/-archive`, `--check-404`, `--export FMT`, `--with-files`, `--limit`) |
| `status [NAME]` | Site summary / `--table` per-PDF view / session overview with no name |
| `rules NAME URL` | Per-clause veraPDF results with ignore-policy annotations |
| `failures [NAME]` | Crawl/verify failure diagnostics (why a scan found nothing) |
| `check-404 NAME` | Refresh dead-link status for PDFs + parent pages |
| `export csv\|json\|excel\|html [SITE] --out PATH [--all] [--with-files] [--references]` | Reports (one row per unique PDF; `--references` expands the link graph) |
| `archive apply NAME` / `archive test URL` | Archive-heuristic flagging / dry-run |
| `eval PATH [--profile P.yaml]` | Score the classifier against pre-sorted ground truth |

### Lifecycle — documents & triage
| Command | What it does |
|---|---|
| `doc sync NAME` | Create/refresh lifecycle documents from scan evidence (auto after crawl/verify) |
| `doc list [NAME] [--status S] [--assignee E] [--needs-triage] [-n N]` | Priority-ordered work items |
| `doc show ID` | Full card: fields, scan signals, audit history |
| `doc set ID [--assignee E] [--due D] [--tier bronze\|silver\|gold] [--route in_house\|vendor\|owner] [--critical] [--audience] [--playbook]` | Workflow metadata |
| `doc advance ID STATUS [--reason R]` | Manual transition (scanner-only states refused) |
| `doc board [NAME]` | Status-column counts |
| `triage NAME [--limit N]` | Guided decision-tree wizard per untriaged document |
| `triage NAME --auto` | Stage rule-based proposals (dead links, archive candidates); confirm once |

### Lifecycle — work queue & QA
| Command | What it does |
|---|---|
| `next --me EMAIL [--site S]` | Claim the top-priority queued document; prints the task card + checklist |
| `check ID --me EMAIL` | Walk the acceptance checklist (yes / no / na; one "no" blocks) |
| `task verify ID --file PDF --me EMAIL` | Machine gate: veraPDF + classifier must pass the edited file |
| `task block ID --reason R --me EMAIL` | Return to queue with a recorded reason |
| `qa next --me EMAIL` | Next reviewable document (never your own work) |
| `qa pass ID --me EMAIL` / `qa fail ID --reason R --me EMAIL` | Four-eyes verdict |
| `recheck NAME` | **The closed loop**: confirm removals (HEAD 404) and republished/replaced files (download + re-verify) |

Worker identity: `--me <email>` or the `PDFSCAN_ME` env var. Assignees, workers,
and QA reviewers are `person` records identified by email.

### Outreach & vendors
| Command | What it does |
|---|---|
| `outreach draft TEMPLATE [--site S] [--owner K] [--person EMAIL] [--docs 1,2]` | Render a message into a new thread (templates: replace_request, reminder, escalation, removal_confirm) |
| `outreach send MSG_ID` | Log the touch (you email it yourself); starts the follow-up clock |
| `outreach log THREAD "note" [--next DAYS] [--close]` | Record an owner response |
| `outreach due` | Today's chase list |
| `outreach list [--site S] [--status S]` / `outreach show THREAD` | Threads / full history |
| `outreach escalate THREAD` | Re-address to a manager in the owner org + stage an escalation draft |
| `vendor bundle NAME --out DIR` | Package vendor-routed documents + manifest.csv |

### Ownership, people & approvals
| Command | What it does |
|---|---|
| `owner add\|list\|show\|remove` | Org-level site owners |
| `person add EMP_ID NAME [--email E] [--manager]` / `person list\|remove\|assign\|unassign` | People (email = lifecycle identity) |
| `whois NAME` | A site's owner + responsible people |
| `people import [--sites] [--employees] [--managers] [--assignments]` | Bulk CSV roster load |
| `approvals list [--status S]` | Agent-staged actions awaiting you |
| `approvals approve ID [--note N]` | Approve **and execute** under your identity |
| `approvals reject ID --reason R` | Refuse (nothing executes; the agent sees why) |

---

## Understanding the results

Per PDF, `status`/exports report: **tagged** (false = hard PDF/UA fail),
**image_only** (scan needing OCR; veraPDF-authoritative), **violations /
failed_checks** (after the acrobat-safe ignore profile), **title_set /
language_set / page_count / has_form / has_table**, crawl provenance
(**offsite / via_resolver / archived / 404**), **references** (pages linking
it), and **local_path** (the saved copy). The read-time classifier derives
**good_to_go** / **fit_for_automated_tagging** / **needs_manual_remediation**.

On top of that, each document carries its lifecycle **status** (see the state
machine above) and **disposition** — the triage decision:

| Disposition | Meaning | Route |
|---|---|---|
| `remediate` | fix the PDF's tagging | work queue |
| `convert_to_html` | content belongs on a webpage | work queue |
| `rebuild_form` | internal form → web form | work queue |
| `provide_alternative` | full conformance infeasible; equivalent alternative | work queue |
| `fix_at_source` | untaggable failure; owner must fix the source | outreach |
| `remove` | unused/dead; take it down | outreach → recheck confirms |
| `archive_exempt` | ADA archived-content exception (4 conditions, hash-policed) | archive |
| `keep_accommodate` | external/gov form; accommodate on request | terminal, documented |

---

## Configuration

Global settings: `config/settings.yaml`. Per-site config lives in the DB.
Precedence: **CLI flag > env (`PDFSCAN_*`) > settings.yaml > defaults**.

**Policy files** — all applied at *read time* (edit → re-rank/re-label, no
rescan), all tolerant of being absent:

| File | Controls |
|---|---|
| `config/classification.yaml` | the three-way triage classifier thresholds |
| `config/ignore_profiles.yaml` | acrobat-safe veraPDF rules excluded from counts |
| `config/policy.yaml` | **compliance & archive-cutoff dates** (the DOJ dates moved once already — they're data, not code), priority weights, deadline boost, auto-triage toggles, outreach follow-up days |
| `config/playbooks.yaml` | per-document-type worker checklists (override/add) |
| `config/outreach_templates.yaml` | outreach message templates + merge fields |

**Environment variables**

| Variable | Effect |
|---|---|
| `PDFSCAN_CONFIG` | Path to `settings.yaml` |
| `PDFSCAN_OUTPUT_ROOT` | Relocate all outputs under one folder |
| `PDFSCAN_DB_PATH` / `PDFSCAN_EXPORT_DIR` / `PDFSCAN_STORAGE_ROOT` / `PDFSCAN_TEMP_DIR` | Per-output overrides |
| `PDFSCAN_SESSION` / `PDFSCAN_SESSION_ROOT` / `PDFSCAN_SESSIONS_FILE` | Session selection / registry |
| `PDFSCAN_VERAPDF` | Explicit veraPDF executable |
| `PDFSCAN_ME` | Worker/QA identity (email) for `next`/`check`/`task`/`qa` |
| `PDFSCAN_MCP_ACTOR` / `PDFSCAN_MCP_USER` | Agent identity / authorizing human on MCP audit events |

Saved copies are content-addressed by default
(`{root}/{site}/{hash}.pdf` — identical bytes stored once); tokens:
`{root} {site} {path} {filename} {hash} {date}`.

---

## Claude Desktop (MCP) & Skill

The MCP server (`pdfscan-mcp`, stdio) exposes **58 tools that fully mirror the
CLI** — scanning, exports, ownership, the whole lifecycle (triage, work queue,
QA, recheck), outreach, vendor bundling, and approvals. Add to Claude Desktop:

```json
{
  "mcpServers": {
    "pdfscan": {
      "command": "C:\\path\\to\\sfbrn-pdf-scanner\\.venv\\Scripts\\pdfscan-mcp.exe",
      "env": {
        "PDFSCAN_CONFIG": "C:\\path\\to\\sfbrn-pdf-scanner\\config\\settings.yaml",
        "PDFSCAN_SESSION": "audit",
        "PDFSCAN_MCP_USER": "you@example.edu"
      }
    }
  }
}
```

Rules the server enforces on agents (in code, not prompts):

- **Drafting is free, sending is human.** `outreach_draft` works;
  `request_outreach_send` stages a pending approval. You resolve it with
  `pdfscan approvals approve|reject` — approval executes under *your* identity.
- **Bulk changes are staged.** `auto_triage(apply=true)` creates an approval,
  not dispositions.
- **No claiming completion.** Scanner-only states are rejected; the agent is
  told to run `recheck_site` and let the evidence speak.
- Everything is audit-logged with the agent identity and authorizing human.

The database auto-migrates on first use. `crawl_site` and `run_pipeline` run
in a subprocess so Scrapy's Twisted reactor never clashes with the MCP event
loop. Every tool reports failures as structured `{"error", "error_type"}`
results rather than raising.

**Skill**: `skill/SKILL.md` describes the CLI workflow for a Claude agent that
can run shell commands.

---

## Architecture

```
service/    ScannerService facade — CLI, MCP, and Skill all call this
lifecycle/  state machine (SCANNER_ONLY enforcement), evidence sync,
            recheck closed loop, auto-triage rules, priority scoring
config/     settings, sessions, policy/playbooks/outreach-template loaders,
            veraPDF ignore + classification profiles
models/     dataclasses (Site, PdfFile, PdfReport, Document, enums)
db/         sqlite engine, schema (v10), versioned migrations, repositories
            (sites, pdfs, reports, failures, owners, documents, events,
             checklists, outreach, approvals)
scraper/    one generic Scrapy spider, pipelines, playwright wiring
resolvers/  Box (+ future Drive/SharePoint) special-case URL resolution
pdf/        download (atomic + truncation-checked), veraPDF, analyze, verify
classify/   three-signal remediation classifier + eval harness
people/     CSV roster importer (owners / people / assignments)
storage/    content-addressed remediation file layout
pipeline/   archive heuristics, 404 refresh
exporters/  csv / json / excel / html + remediation & vendor bundles
cli/        Typer surface (scan, doc, triage, work, qa, outreach, vendor,
            approvals, sessions, owners/people)
mcp/        58-tool server (framework-agnostic handlers + FastMCP adapter)
utils/      url scope, http, tool checks
```

Key tables: `pdf_files` (the link graph — one row per PDF *reference*, by
design), `pdf_report` + `report_rule` (machine facts, keyed by content hash),
`document` (the lifecycle work item — one per unique PDF), `event` (append-only
audit trail), `checklist_item`, `outreach_thread`/`outreach_message`,
`pending_approval`.

Design rationale, research citations, and the phase history:
[`docs/lifecycle-design.md`](docs/lifecycle-design.md).

---

## Development

```powershell
python -m pytest -q                       # test suite (357 tests)
ruff check src/pdfscan tests              # lint
```

The CLI, MCP, and Skill must stay thin: new behavior belongs in
`pdfscan.service.ScannerService` so all three surfaces inherit it. Lifecycle
state changes go through `lifecycle.machine.advance()` — never write `status`
directly — so validation and the audit trail can't be bypassed.
