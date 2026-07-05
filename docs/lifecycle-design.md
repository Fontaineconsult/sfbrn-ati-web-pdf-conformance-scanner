# pdfscan Lifecycle Extension — Design

**Goal:** extend pdfscan from a *scanner* (scan → verify → report) into a *remediation
lifecycle system* (… → human review → human remediation → owner outreach → confirmed
accessible), reliable enough to project-manage, with work units simple enough for
lightly trained workers, run by an architect, and fully drivable by an AI agent.

Grounded in deep research on mature programs (OSU, U-M, SFSU D-PAR, UW ATS, CSU
Fullerton ATI, Section 508 AED COP), commercial tools (Equidox, CommonLook Clarity,
Siteimprove, Allyant), CRM-lite schemas (FluentCRM, Monica), and Anthropic/MCP
agent-tooling guidance. Key citations inline; full claim dump in the session research
notes.

---

## 0. The one structural insight

**pdfscan already owns the closed loop that ticket systems lack.** Every human action
in this lifecycle has a machine-verifiable outcome that the existing crawler/verify
machinery can check:

| Human action | Machine verification (already built) |
|---|---|
| Remediated the PDF in Acrobat | re-verify file → veraPDF passes, new hash |
| Replaced file on the website | re-crawl → new `file_hash` at same URL → auto re-verify |
| Removed the PDF | `check-404` → `pdf_404 = 1` confirms |
| Converted to HTML / rebuilt form | re-crawl → PDF gone, page link changed |
| Claimed "archived, unmodified" | re-crawl hash comparison detects modification → voids exemption (OSU rule) |

Commercial tools stop at "download the fixed PDF and re-publish it yourself"
(Siteimprove explicitly ends there). CSUF and UW run remediation through generic
ticketing systems with no verification loop. **pdfscan's differentiator: no lifecycle
state is "done" because a human said so — it's done when the scanner confirms it.**
Design everything around that.

---

## 1. Research findings → design decisions

### 1.1 Triage is a decision tree, not a severity sort (verified, 3-0 votes)

Every mature program starts triage with **"is it still in use?"** (U-M's first gate:
unused → remove, no remediation work). Then:

- **Archive exemption** (OSU/SFSU, ADA Title II): eligible only if **all four** hold —
  created before the compliance deadline, kept for reference/recordkeeping, unmodified
  since archiving, clearly labeled + stored in a designated archive area. Not a
  terminal state: accessible version still owed **on request**, and **any modification
  voids it** (narrow allowlist: server migration, URL change, PII redaction).
- **Frequently-updated content → don't remediate a PDF at all** (U-M): every edit
  breaks the tagging; convert to a webpage instead.
- **Text documents → convert to HTML** preferentially (U-M).
- **Forms**: internal → rebuild as web form; external government forms → keep as-is,
  provide accommodation (U-M).
- **Sensory-characteristic / contrast failures → cannot be fixed in the PDF**; route
  to the owner to fix the *source* document (Section 508 AED COP).
- **Image-only scans → OCR branch first**, mandatory precondition (AED COP).
- **Alternative accessible version** is an accepted terminal outcome when full
  conformance isn't feasible (AED COP).

UW's report is the cautionary tale: their "high impact, high profile" triage criteria
are admittedly subjective and inconsistently applied. **Encode the tree; don't leave
disposition to judgment calls.**

→ **Design:** a `disposition` enum + a guided triage walk (CLI wizard / MCP tool) that
asks the tree's questions in order and records answers + reason. Dispositions:

```
remediate | convert_to_html | rebuild_form | fix_at_source |
provide_alternative | archive_exempt | remove | keep_accommodate
```

### 1.2 Deadlines are policy data, not constants

Sources conflict because DOJ extended the rule: April 24 2027 (entities ≥50k
population) / April 26 2028 (<50k) per the interim final rule; OSU cites April 26 2027;
SFSU's checklist still says April 24 2026. → **deadlines live in `config/policy.yaml`**
(compliance_date, archive_cutoff_date), used by triage eligibility checks and priority
scoring. Never hardcode.

### 1.3 Work-queue model (Equidox is the best prior art)

Equidox: per-page validation checkmarks, admin assignment to users/groups, ≤5
color-coded global labels, in-document page notes, dashboard counting
imported/exported/validated. Siteimprove: per-issue assignment to named people,
severity-ordered fix lists, one composite trend score for leadership. UW ATS:
student workers do the work (3–4 months to train), ~10 pages/hour at ~$25.54/hr
in-house vs $8/page vendor — effort estimation drives in-house-vs-vendor routing.

→ **Design:** the work item is the *unique document* (site + pdf_url — same key as
`collapse_references`). Fields: `assignee`, `effort_tier` (bronze/silver/gold, Orbis
Cascade's labor-based tiers), `page_count`-derived estimate, `route`
(in_house|vendor|owner), `due_date`. No per-page granularity in v1 (pdfscan doesn't
edit PDFs; page-level state belongs to the editing tool).

### 1.4 Acceptance criteria: binary checklist + two-gate QA (AED COP)

The federal AED COP model: every checklist condition answered **Yes or N/A — a single
No blocks acceptance**. And automated checking alone is *never* sufficient: human
visual verification (reading order, alt-text quality, heading structure) is a
mandatory separate gate. Siteimprove's guidance adds a third gate (screen-reader
testing) for high-stakes docs.

→ **Design:** per-document checklist instantiated from a **playbook template keyed by
document type** (pdfscan's analysis signals pick the playbook automatically):

| Signal (already stored) | Playbook |
|---|---|
| `image_only` | scan_ocr (OCR → suspects → tag → re-test, AED COP sequence) |
| `has_form` | forms (field tagging, tab order, labels) |
| `has_table` | tables (header cells, scope/span) |
| else | standard (Clemson's 9-step order) |

Acceptance = all items yes/na **and** veraPDF re-verify passes **and** a QA reviewer
(≠ worker) signs off. `qa_by != worked_by` enforced.

### 1.5 Outreach: automated-first, escalate on silence (CSUF), FluentCRM schema

CSUF: notifications are automated; humans intervene only when owners ignore them;
scan staleness (>90 days) is itself a failure state. FluentCRM's schema is the
CRM-lite pattern to copy: per-recipient message rows with `status` +
`scheduled_at`; sequences with per-contact `next_execution_time`; a notes table
with a `type` discriminator. Monica confirms personal-CRM feature sets do *not*
cover escalation/SLA — that part is ours to design.

→ **Design:** `outreach_thread` (per owner × subject) + `outreach_message` (per
touch, with template, status, `respond_by`) + `next_action_at` on the thread.
`pdfscan outreach due` = the daily chase list. Escalation ladder: owner → manager
(`person.is_manager` already exists) → site fallback contact. Templates in
`config/outreach_templates/` with merge fields ({{site}}, {{pdf_list}}, {{deadline}}).

### 1.6 AI-agent drivability (Anthropic guidance + MCP elicitation + audit research)

- **Lifecycle-level tools, not CRUD** ("schedule_event, not list_users + create_event"):
  `triage_document`, `get_next_task`, `complete_checklist`, `record_decision`,
  `draft_outreach`, `advance_lifecycle`. Namespace as the surface grows.
- **Concise/detailed `response_format` param**; paginate/truncate list responses.
- **Approval gates**: outward or destructive actions (sending outreach email, marking
  removed, bulk dispositions) are **two-phase**: agent *drafts/stages*, a human
  *approves*. MCP elicitation where the client supports it; fallback = a durable
  `pending_approval` row the architect clears via `pdfscan approve` (OpenAI SDK
  pattern: serialized, durable pending state; sticky "always allow" decisions).
- **Audit trail** (mintmcp field list): every state transition and tool call logs
  actor (`human:<name>` | `agent:<model>`), authorizing user, input summary, before →
  after, timestamp. Append-only `event` table. This is also the compliance story —
  Clarity sells "documentation of all compliance efforts" as a feature.

### 1.7 Prioritization: impact-based, and we already have the traffic proxy

Equidox/Siteimprove/blogs converge: prioritize by user impact — forms, high-traffic,
onboarding/compliance docs first. pdfscan's link graph (`references` count — the
per-(pdf_url, parent_url) rows that are BY DESIGN) **is a built-in visibility proxy**:
a PDF linked from 177 pages (nav/footer) outranks one linked once.

→ `priority_score = w1·references + w2·has_form + w3·violations + w4·critical_flag
+ w5·deadline_proximity` — weights in `config/policy.yaml`, recomputed at read time
like the classifier (same philosophy: retune without rescanning).

---

## 2. Schema (migrations v7…)

```sql
-- One row per unique document: THE lifecycle work item.
-- Key matches collapse_references: (site_id, pdf_url).
CREATE TABLE document (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id         INTEGER NOT NULL REFERENCES site(id) ON DELETE CASCADE,
    pdf_url         TEXT NOT NULL,
    -- lifecycle
    status          TEXT NOT NULL DEFAULT 'discovered',
    disposition     TEXT,              -- NULL until triaged (enum §1.1)
    disposition_reason TEXT,
    -- triage inputs
    in_active_use   INTEGER,           -- NULL=unknown, 0/1 (first gate, U-M)
    audience        TEXT DEFAULT 'public',  -- public | internal (SFSU Title I/II split)
    critical_flag   INTEGER NOT NULL DEFAULT 0,  -- serves critical service/form
    created_date    TEXT,              -- from PDF metadata (archive cutoff check)
    -- work
    assignee        TEXT,              -- person.employee_id or free label
    route           TEXT,              -- in_house | vendor | owner
    effort_tier     TEXT,              -- bronze | silver | gold
    due_date        TEXT,
    playbook        TEXT,              -- scan_ocr | forms | tables | standard
    -- archive-exemption tracking (OSU 4 conditions + void detection)
    archive_labeled INTEGER NOT NULL DEFAULT 0,
    archived_at     TEXT,
    archived_hash   TEXT,              -- hash at archive time; drift = exemption void
    UNIQUE (site_id, pdf_url)
);

-- Status transitions + every consequential action. Append-only.
CREATE TABLE event (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type  TEXT NOT NULL,        -- document | outreach | approval | site
    entity_id    INTEGER NOT NULL,
    action       TEXT NOT NULL,        -- status_change | decision | checklist | sent | ...
    actor        TEXT NOT NULL,        -- human:<name> | agent:<model>
    authorized_by TEXT,                -- human identity when actor is an agent
    detail_json  TEXT,                 -- {from, to, reason, input_summary, ...}
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Playbook checklist instances (AED COP: all yes/na or blocked).
CREATE TABLE checklist_item (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id  INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    step_no      INTEGER NOT NULL,
    prompt       TEXT NOT NULL,
    answer       TEXT,                 -- yes | no | na | NULL
    answered_by  TEXT,
    answered_at  TEXT,
    UNIQUE (document_id, step_no)
);

-- CRM-lite (FluentCRM pattern): thread per owner×subject, message per touch.
CREATE TABLE outreach_thread (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id      INTEGER REFERENCES site_owner(id),
    person_id     INTEGER REFERENCES person(id),
    site_id       INTEGER REFERENCES site(id),
    subject       TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open',   -- open | responded | escalated | closed
    escalation_level INTEGER NOT NULL DEFAULT 0,
    next_action_at TEXT,               -- drives `outreach due`
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE outreach_message (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   INTEGER NOT NULL REFERENCES outreach_thread(id) ON DELETE CASCADE,
    direction   TEXT NOT NULL,         -- out | in
    template    TEXT,
    body        TEXT,
    status      TEXT NOT NULL DEFAULT 'draft',  -- draft | approved | sent | responded | bounced
    sent_at     TEXT,
    respond_by  TEXT                   -- SLA date
);
CREATE TABLE thread_document (         -- which docs a thread is chasing
    thread_id   INTEGER NOT NULL REFERENCES outreach_thread(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    UNIQUE (thread_id, document_id)
);

-- Two-phase agent actions (durable pending approvals; OpenAI SDK pattern).
CREATE TABLE pending_approval (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type  TEXT NOT NULL,        -- send_outreach | mark_removed | bulk_disposition
    payload_json TEXT NOT NULL,
    requested_by TEXT NOT NULL,        -- agent:<model>
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected
    resolved_by  TEXT,
    resolved_at  TEXT,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

`pdf_files`/`pdf_report` are untouched — machine facts stay separate from workflow
state (Clarity's monitoring-vs-remediation split). `document` rows are created/synced
from `collapse_references` during crawl/verify.

### Document status machine

```
discovered → verified → triaged ─┬─ remediate:      queued → in_progress → auto_check_passed → qa_review → remediated → awaiting_republish → confirmed_live
                                 ├─ convert/rebuild: queued → in_progress → replacement_live → confirmed_live
                                 ├─ fix_at_source:   sent_to_owner → awaiting_replacement → confirmed_live   (re-crawl detects new hash)
                                 ├─ remove:          removal_requested → confirmed_removed                    (check-404 confirms)
                                 ├─ archive_exempt:  archive_pending → archived                               (hash drift ⇒ back to triaged)
                                 └─ keep_accommodate: accommodation_noted (terminal, documented)
```

Transitions are validated in one place (`lifecycle.py`); every transition writes an
`event`. The `confirmed_*` states can **only** be entered by the scanner
(recheck/crawl/check-404) — never by hand. That's the closed loop.

---

## 3. CLI surface (architect + worker + PM views)

```
# Architect / triage
pdfscan triage <site> [--auto]        # guided decision-tree walk per pending doc;
                                      # --auto applies policy rules (archive heuristic +
                                      # created_date + in_active_use) and stages proposals
pdfscan doc show <id>                 # full card: signals, history, thread links
pdfscan doc set <id> --assignee A --due D --tier bronze --route in_house
pdfscan approve [<id>] [--all]        # clear pending agent approvals

# Worker (lightly trained; the whole surface they need)
pdfscan next --me alice               # claim next queued doc: prints task card —
                                      #   saved copy path, playbook steps, checklist
pdfscan check <id>                    # interactive yes/no/na checklist walk
pdfscan task verify <id> --file p.pdf # re-run veraPDF on the edited file → auto-advance
pdfscan task block <id> --reason "…"  # can't proceed; goes back to architect queue

# QA
pdfscan qa next --me bob              # docs in qa_review, excluding own work
pdfscan qa pass|fail <id> [--reason]

# Outreach
pdfscan outreach draft <owner> --docs 12,14 --template replace_request
pdfscan outreach send <msg-id>        # human-gated; agents can only draft
pdfscan outreach log <thread> --in "owner replied: will fix by Friday" --next 2026-07-20
pdfscan outreach due                  # today's chase list (next_action_at <= today)
pdfscan outreach escalate <thread>    # bump level: owner → manager → site fallback

# Closed loop + PM
pdfscan recheck <site>                # re-crawl/re-verify docs in awaiting states;
                                      # auto-advance to confirmed_* on evidence
pdfscan board [<site>]                # status-column counts (kanban-in-terminal)
pdfscan report progress --out p.html  # trend + per-owner/per-site burndown
pdfscan log <doc-id>                  # audit history
```

Design rule: **the worker never triages and never talks to owners** — they get a
card, a checklist, and a verify command. Triage judgment and outreach stay with the
architect/agent (UW's failure mode was making scoping everyone's judgment call).

---

## 4. MCP tools (agent surface)

New lifecycle-level tools (consolidated workflows, not CRUD — Anthropic guidance):

| Tool | Notes |
|---|---|
| `triage_document(doc_id, answers)` | walks the same tree; records disposition + events |
| `propose_triage(site, rule_set)` | bulk: stage disposition proposals → pending_approval |
| `get_work_queue(filter, response_format)` | paginated; concise/detailed |
| `get_next_task(assignee)` | task card incl. playbook + checklist |
| `complete_checklist_item(doc_id, step, answer)` | |
| `advance_lifecycle(doc_id, to_state, reason)` | validates transitions; confirmed_* states rejected (scanner-only) |
| `draft_outreach(owner, doc_ids, template)` | returns draft; **cannot send** |
| `request_send(message_id)` | → pending_approval row (elicitation when client supports it) |
| `recheck_documents(site)` | the closed-loop verifier |
| `project_status(response_format)` | board + burndown for the agent's reporting |

Guard policy: read tools free; state-changing tools logged with `authorized_by`;
outward/destructive tools (`send`, `mark_removed`, bulk ops) always two-phase. Every
call → `event` row. This gives the agent full drive of the lifecycle while keeping
the architect as the only path to the outside world.

---

## 5. Phasing

| Phase | Scope | Value unlocked |
|---|---|---|
| **1. Document layer + triage** | `document` + `event` tables, sync from crawl/verify, disposition enum, `pdfscan triage` wizard + `--auto`, `doc show/set`, policy.yaml deadlines, priority score | Every PDF has a lifecycle state + audit trail; PM can see the whole board |
| **2. Work queue + closed loop** | playbooks + `checklist_item`, `next/check/task verify/block`, `qa` commands, `recheck` auto-advance | Lightly trained workers productive; scanner verifies their work |
| **3. Outreach CRM** | threads/messages/templates, `due`/`escalate`, thread↔doc links | Owner chasing becomes systematic, not email archaeology |
| **4. Agent surface** | MCP lifecycle tools, `pending_approval` + `approve`, audit hardening | AI agent runs the process end-to-end under human gates |

Each phase is independently shippable and testable with the existing patterns
(repositories + facade + thin CLI/MCP adapters + pytest).

---

## 6. Decisions (resolved 2026-07-04)

1. **Worker identity**: via `person`, identified by **email** (employee_id retained
   for CSV import compat). `document.assignee_email` + `PersonRepository.get_by_email`;
   unknown emails warn but don't block.
2. **Email sending**: **log-only** — `outreach send` records the touch; no SMTP.
3. **Analytics**: real usage = GA4/Matomo download events or server access logs per
   PDF URL. Until an export is available, `references` (link-graph in-degree) is the
   visibility proxy; the priority `download` weight ships at 0 and an
   `import-metrics` command will populate real counts later.
4. **Vendor routing**: keep — infra to push content bundles to vendors is wanted.
   `document.route ∈ {in_house, vendor, owner}`; a `vendor bundle` export (reusing
   `exporters/bundle.py`) lands in Phase 2/3.
5. **Dates**: PDF-metadata CreationDate rejected — **upload/posted date** is what
   matters and what the scanner can attest: `first_seen_at` (earliest crawl
   observation) + `http_last_modified` (server header, captured at verify).

## 7. All four phases — implemented

**Phase 1** (schema v7): `document` + `event` tables; `DocStatus`/`Disposition` enums and
transition machine with `SCANNER_ONLY` states enforced (`lifecycle/machine.py`);
evidence sync wired into crawl + verify (`lifecycle/sync.py`) including compliant
promotion/demotion and **archive-exemption voiding on hash drift**; auto-triage rules
+ playbook routing (`lifecycle/triage.py`); read-time priority scoring
(`lifecycle/priority.py`, weights in `config/policy.yaml`); CLI: `pdfscan triage`
(wizard + `--auto`), `pdfscan doc sync|list|show|set|advance|board`. Facade methods
for all of it (MCP exposure lands in Phase 4).

**Phase 2** (schema v8): `checklist_item` table + `worked_by`/`qa_by`/`remediated_hash`
on document; playbook templates in `config/playbooks.py` (standard / scan_ocr /
forms / tables, override via `config/playbooks.yaml`); worker surface `pdfscan next`
(claim + card), `pdfscan check` (AED COP all-yes/na gate), `pdfscan task verify
--file` (veraPDF + classifier must say good_to_go; stores the report hash-keyed and
remembers `remediated_hash`), `pdfscan task block`; QA surface `pdfscan qa next|pass|
fail` with the four-eyes rule (`qa_by != worked_by`) enforced; and **`pdfscan
recheck <site>`** — the only path into `confirmed_live`/`confirmed_removed`: HEAD
confirms removals, download + re-verify confirms republished/replaced files, live
results land back in `pdf_files`/`pdf_report`, and "owner replaced it but it still
fails" is detected and logged. Worker identity via `--me <email>` or `PDFSCAN_ME`.

**Phase 3** (schema v9): outreach CRM — `outreach_thread`/`outreach_message`/
`thread_document` tables; built-in templates (replace_request / reminder /
escalation / removal_confirm) in `config/outreach.py` with safe merge-field
rendering and `config/outreach_templates.yaml` override; CLI `pdfscan outreach
draft|send|log|due|list|show|escalate`. Log-only by design: `draft` renders,
the human emails it, `send` records the touch and starts the follow-up clock
(`outreach.follow_up_days` in policy.yaml); `due` is the chase list; `escalate`
re-addresses to a manager in the owner org (`person.is_manager`) and stages an
escalation draft on the same thread. Recipient resolution: --person email >
--owner key > site's owner org (non-manager member preferred for first touch).
Plus `pdfscan vendor bundle <site> --out DIR`: copies vendor-routed open
documents' saved files under human names with a manifest.csv.

**Phase 4** (schema v10): the agent surface. `pending_approval` table +
`ApprovalRepository`; facade `request_approval`/`list_approvals`/
`resolve_approval` with a whitelisted executor dispatch (send_outreach,
apply_auto_triage) — approving EXECUTES under the approver's identity with the
agent's request preserved; CLI `pdfscan approvals list|approve|reject`. The MCP
server now fully mirrors the CLI (58 tools): documents/triage
(`sync_documents`, `list_documents`, `show_document`, `set_document`,
`triage_document`, `auto_triage`, `advance_document`, `document_board`), work
queue/QA (`claim_next_task`, `get_task_card`, `answer_checklist`,
`verify_task_file`, `block_task`, `qa_next`, `qa_review`), the closed loop
(`recheck_site`), outreach (`outreach_draft`, `request_outreach_send`,
`outreach_log|due|list|show|escalate`), `vendor_bundle`, `list_approvals`, and
`show_site`. Hard agent limits, enforced in code and stated in the server
instructions: scanner-only states unreachable via `advance_document`; outreach
sends and bulk auto-triage are stage-only (`request_outreach_send`,
`auto_triage(apply=true)` → pending approval). Agent identity
(`PDFSCAN_MCP_ACTOR`, default `agent:mcp`) and authorizing human
(`PDFSCAN_MCP_USER`) land on every audit event.

The lifecycle system described in this document is fully built. Future work
beyond it: real analytics import for priority (`download` weight), SMTP if
log-only ever becomes limiting, and per-page progress if the team adopts an
editing tool with page state.
