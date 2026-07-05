"""Generalized SQLite schema (DDL) and table creation."""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 10

DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS site (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    config_json TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    notes       TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- v4: org-level owner (responsible group). Fresh DBs get this column with the
    -- FK action here; existing DBs get it via the ALTER in migrations.py. Forward
    -- FK reference to site_owner is fine (SQLite resolves FK targets at run time).
    owner_id    INTEGER REFERENCES site_owner(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS pdf_files (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pdf_url      TEXT NOT NULL,
    parent_url   TEXT NOT NULL,
    site_id      INTEGER NOT NULL,
    file_hash    TEXT,
    via_resolver TEXT,
    offsite      INTEGER NOT NULL DEFAULT 0,
    local_path   TEXT,
    scanned_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    pdf_404      INTEGER NOT NULL DEFAULT 0,
    parent_404   INTEGER NOT NULL DEFAULT 0,
    archived     INTEGER NOT NULL DEFAULT 0,
    removed      INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (site_id) REFERENCES site(id) ON DELETE CASCADE,
    UNIQUE (pdf_url, parent_url)
);
CREATE INDEX IF NOT EXISTS ix_pdf_files_site ON pdf_files(site_id);
CREATE INDEX IF NOT EXISTS ix_pdf_files_hash ON pdf_files(file_hash);

CREATE TABLE IF NOT EXISTS pdf_report (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    pdf_hash      TEXT NOT NULL UNIQUE,
    violations    INTEGER NOT NULL DEFAULT 0,
    failed_checks INTEGER NOT NULL DEFAULT 0,
    tagged        INTEGER NOT NULL DEFAULT 0,
    image_only    INTEGER NOT NULL DEFAULT 0,
    text_type     TEXT,
    title_set     INTEGER NOT NULL DEFAULT 0,
    language_set  INTEGER NOT NULL DEFAULT 0,
    page_count    INTEGER,
    has_form      INTEGER NOT NULL DEFAULT 0,
    complex_graphic INTEGER NOT NULL DEFAULT 0,
    has_table     INTEGER NOT NULL DEFAULT 0,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Per-rule veraPDF results, stored verbatim (no ignore policy applied) so the
-- ignore profile can be re-evaluated without re-running veraPDF. One row per
-- failing clause/test; aggregates in pdf_report are derivable from these.
CREATE TABLE IF NOT EXISTS report_rule (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    pdf_hash      TEXT NOT NULL,
    clause        TEXT,
    test_number   TEXT,
    status        TEXT,
    failed_checks INTEGER NOT NULL DEFAULT 0,
    specification TEXT,
    description   TEXT,
    FOREIGN KEY (pdf_hash) REFERENCES pdf_report(pdf_hash) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_report_rule_hash ON report_rule(pdf_hash);

CREATE TABLE IF NOT EXISTS failure (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id       INTEGER,
    pdf_id        INTEGER,
    error_message TEXT NOT NULL,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (site_id) REFERENCES site(id) ON DELETE SET NULL,
    FOREIGN KEY (pdf_id) REFERENCES pdf_files(id) ON DELETE SET NULL
);
-- v6: failure counts run on every `status` call; keep the per-site lookup indexed.
CREATE INDEX IF NOT EXISTS ix_failure_site ON failure(site_id);

-- v4: site ownership / responsible people. A site_owner is an org-level group
-- (e.g. a content-manager security group); a site references one owner; people
-- belong to owners many-to-many via person_owner. "Responsible people for a
-- site" = the members of that site's owner.
CREATE TABLE IF NOT EXISTS site_owner (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL UNIQUE,
    label       TEXT,
    notes       TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS person (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id TEXT NOT NULL UNIQUE,
    full_name   TEXT NOT NULL,
    email       TEXT,
    is_manager  INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS person_owner (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL,
    owner_id  INTEGER NOT NULL,
    FOREIGN KEY (person_id) REFERENCES person(id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id) REFERENCES site_owner(id) ON DELETE CASCADE,
    UNIQUE (person_id, owner_id)
);
CREATE INDEX IF NOT EXISTS ix_person_owner_owner ON person_owner(owner_id);
CREATE INDEX IF NOT EXISTS ix_person_owner_person ON person_owner(person_id);

-- v7: remediation lifecycle. One document row per unique PDF (site + pdf_url,
-- the same key collapse_references reports on); pdf_files stays the link graph
-- and pdf_report the machine facts. Workflow state lives here.
CREATE TABLE IF NOT EXISTS document (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id         INTEGER NOT NULL,
    pdf_url         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'discovered',
    disposition     TEXT,
    disposition_reason TEXT,
    in_active_use   INTEGER,           -- NULL = unknown (first triage gate)
    audience        TEXT NOT NULL DEFAULT 'public',
    critical_flag   INTEGER NOT NULL DEFAULT 0,
    first_seen_at   TEXT,              -- scanner-observed upload/posted proxy
    http_last_modified TEXT,           -- server Last-Modified at last download
    assignee_email  TEXT,
    route           TEXT,              -- in_house | vendor | owner
    effort_tier     TEXT,              -- bronze | silver | gold
    due_date        TEXT,
    playbook        TEXT,              -- scan_ocr | forms | tables | standard
    archive_labeled INTEGER NOT NULL DEFAULT 0,
    archived_at     TEXT,
    archived_hash   TEXT,              -- content hash at archive time; drift voids exemption
    -- v8: work-queue fields. worked_by/qa_by are person emails; QA must differ
    -- from the worker. remediated_hash = sha256 of the QA-approved artifact, so
    -- recheck can confirm the live URL now serves it (closed loop).
    worked_by       TEXT,
    qa_by           TEXT,
    remediated_hash TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (site_id) REFERENCES site(id) ON DELETE CASCADE,
    UNIQUE (site_id, pdf_url)
);
CREATE INDEX IF NOT EXISTS ix_document_site ON document(site_id);
CREATE INDEX IF NOT EXISTS ix_document_status ON document(status);
CREATE INDEX IF NOT EXISTS ix_document_assignee ON document(assignee_email);

-- v7: append-only audit trail. Every lifecycle transition, triage decision, and
-- (later) outreach/approval action lands here. Never UPDATE or DELETE rows.
CREATE TABLE IF NOT EXISTS event (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type   TEXT NOT NULL,       -- document | outreach | approval | site
    entity_id     INTEGER NOT NULL,
    action        TEXT NOT NULL,       -- status_change | triage | field_change | ...
    actor         TEXT NOT NULL,       -- scanner | human:<name> | agent:<model>
    authorized_by TEXT,                -- human identity when actor is an agent
    detail_json   TEXT,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_event_entity ON event(entity_type, entity_id);

-- v8: per-document acceptance checklist, instantiated from the document's
-- playbook when a worker claims it. AED COP gate: every item must be answered
-- yes or na before the document can enter QA; a single no blocks it.
CREATE TABLE IF NOT EXISTS checklist_item (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id  INTEGER NOT NULL,
    step_no      INTEGER NOT NULL,
    prompt       TEXT NOT NULL,
    answer       TEXT,                -- yes | no | na | NULL (unanswered)
    answered_by  TEXT,
    answered_at  TEXT,
    FOREIGN KEY (document_id) REFERENCES document(id) ON DELETE CASCADE,
    UNIQUE (document_id, step_no)
);
CREATE INDEX IF NOT EXISTS ix_checklist_doc ON checklist_item(document_id);

-- v9: owner-outreach CRM (log-only; no SMTP). One thread per conversation with
-- an owner/person about a set of documents; one message row per touch (out or
-- in). next_action_at drives the `outreach due` chase list; escalation_level
-- walks owner member -> manager -> site fallback.
CREATE TABLE IF NOT EXISTS outreach_thread (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id          INTEGER,
    owner_id         INTEGER,
    person_id        INTEGER,
    subject          TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'open',   -- open | responded | escalated | closed
    escalation_level INTEGER NOT NULL DEFAULT 0,
    next_action_at   TEXT,
    created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (site_id) REFERENCES site(id) ON DELETE SET NULL,
    FOREIGN KEY (owner_id) REFERENCES site_owner(id) ON DELETE SET NULL,
    FOREIGN KEY (person_id) REFERENCES person(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_outreach_thread_next ON outreach_thread(next_action_at);

CREATE TABLE IF NOT EXISTS outreach_message (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   INTEGER NOT NULL,
    direction   TEXT NOT NULL,                       -- out | in
    recipient   TEXT,                                -- email the touch went to
    template    TEXT,
    body        TEXT,
    status      TEXT NOT NULL DEFAULT 'draft',       -- draft | sent | received
    sent_at     TEXT,
    respond_by  TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (thread_id) REFERENCES outreach_thread(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_outreach_msg_thread ON outreach_message(thread_id);

CREATE TABLE IF NOT EXISTS thread_document (
    thread_id   INTEGER NOT NULL,
    document_id INTEGER NOT NULL,
    FOREIGN KEY (thread_id) REFERENCES outreach_thread(id) ON DELETE CASCADE,
    FOREIGN KEY (document_id) REFERENCES document(id) ON DELETE CASCADE,
    UNIQUE (thread_id, document_id)
);

-- v10: two-phase agent actions. Outward/destructive operations requested by an
-- AI agent (send outreach, bulk triage) are STAGED here and executed only when
-- a human resolves them (pdfscan approvals approve). Durable across sessions.
CREATE TABLE IF NOT EXISTS pending_approval (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type  TEXT NOT NULL,                    -- send_outreach | apply_auto_triage
    payload_json TEXT NOT NULL,
    requested_by TEXT NOT NULL,                    -- agent:<name>
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected
    resolved_by  TEXT,
    resolution_note TEXT,
    resolved_at  TEXT,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_approval_status ON pending_approval(status);
"""


def create_all(conn: sqlite3.Connection) -> None:
    """Create all tables and stamp the schema version (idempotent)."""
    conn.executescript(DDL)
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
