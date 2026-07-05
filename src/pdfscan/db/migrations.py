"""Versioned migration runner. v1 is the initial schema (see schema.py)."""

from __future__ import annotations

import sqlite3

from pdfscan.db.schema import SCHEMA_VERSION, create_all


def current_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row else 0


def migrate(conn: sqlite3.Connection) -> int:
    """Bring the database up to SCHEMA_VERSION. Returns the resulting version.

    Future schema changes add ``if version < N:`` blocks here that ALTER tables
    and bump schema_version.
    """
    create_all(conn)
    version = current_version(conn)
    # v2 adds the report_rule table (created by create_all() above).
    # v3 adds pdf_report.complex_graphic. create_all() handles fresh DBs; an
    # existing pdf_report needs an explicit ALTER (idempotent via PRAGMA check).
    if version < 3:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(pdf_report)")]
        if "complex_graphic" not in cols:
            conn.execute(
                "ALTER TABLE pdf_report ADD COLUMN complex_graphic INTEGER NOT NULL DEFAULT 0"
            )
    # v4 adds ownership: site_owner / person / person_owner (created by create_all
    # above) and a site.owner_id FK column. Existing site tables need the explicit
    # ALTER; fresh DBs get owner_id (with the ON DELETE SET NULL action) from the DDL.
    if version < 4:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(site)")]
        if "owner_id" not in cols:
            conn.execute(
                "ALTER TABLE site ADD COLUMN owner_id INTEGER "
                "REFERENCES site_owner(id) ON DELETE SET NULL"
            )
    # v5 adds pdf_report.has_table (tables detected structurally / heuristically).
    if version < 5:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(pdf_report)")]
        if "has_table" not in cols:
            conn.execute(
                "ALTER TABLE pdf_report ADD COLUMN has_table INTEGER NOT NULL DEFAULT 0"
            )
    # v6 adds the failure(site_id) index (created by create_all above via
    # CREATE INDEX IF NOT EXISTS -- nothing further to do here).
    # v7 adds the remediation-lifecycle tables (document, event) -- both created
    # by create_all above (CREATE TABLE IF NOT EXISTS); nothing further to do here.
    # v8 adds the work-queue columns on document (worked_by/qa_by/remediated_hash)
    # and the checklist_item table (created by create_all above).
    if version < 8:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(document)")]
        for col in ("worked_by", "qa_by", "remediated_hash"):
            if col not in cols:
                conn.execute(f"ALTER TABLE document ADD COLUMN {col} TEXT")
    # v9 adds the outreach tables (outreach_thread/outreach_message/
    # thread_document) -- created by create_all above; nothing further here.
    # v10 adds pending_approval (two-phase agent actions) -- created by
    # create_all above; nothing further here.
    if version != SCHEMA_VERSION:
        conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION,))
        version = SCHEMA_VERSION
    return version
