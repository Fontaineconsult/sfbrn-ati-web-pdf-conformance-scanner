"""Repositories for the remediation lifecycle: document work items + audit events."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from pdfscan.db.repositories.base import BaseRepository
from pdfscan.models import Disposition, DocStatus, Document

# document columns a caller may set via set_fields (workflow metadata, not status).
_SETTABLE = {
    "disposition_reason",
    "in_active_use",
    "audience",
    "critical_flag",
    "assignee_email",
    "route",
    "effort_tier",
    "due_date",
    "playbook",
    "archive_labeled",
    "archived_at",
    "archived_hash",
    "http_last_modified",
    "worked_by",
    "qa_by",
    "remediated_hash",
}


def _row_to_document(row: sqlite3.Row) -> Document:
    return Document(
        id=row["id"],
        site_id=row["site_id"],
        pdf_url=row["pdf_url"],
        status=DocStatus(row["status"]),
        disposition=Disposition(row["disposition"]) if row["disposition"] else None,
        disposition_reason=row["disposition_reason"],
        in_active_use=None if row["in_active_use"] is None else bool(row["in_active_use"]),
        audience=row["audience"],
        critical_flag=bool(row["critical_flag"]),
        first_seen_at=row["first_seen_at"],
        http_last_modified=row["http_last_modified"],
        assignee_email=row["assignee_email"],
        route=row["route"],
        effort_tier=row["effort_tier"],
        due_date=row["due_date"],
        playbook=row["playbook"],
        archive_labeled=bool(row["archive_labeled"]),
        archived_at=row["archived_at"],
        archived_hash=row["archived_hash"],
        worked_by=row["worked_by"],
        qa_by=row["qa_by"],
        remediated_hash=row["remediated_hash"],
    )


class DocumentRepository(BaseRepository):
    def sync_from_pdf_files(self, site_id: int) -> int:
        """Create missing document rows from the link graph (one per unique
        pdf_url) and stamp first_seen_at from the earliest reference. Existing
        rows are left untouched -- status upgrades are the lifecycle's job.
        Returns the number of new documents created."""
        cur = self.conn.execute(
            """
            INSERT INTO document (site_id, pdf_url, first_seen_at)
            SELECT f.site_id, f.pdf_url, MIN(f.scanned_at)
            FROM pdf_files f
            WHERE f.site_id = ? AND f.removed = 0
            GROUP BY f.pdf_url
            ON CONFLICT(site_id, pdf_url) DO NOTHING
            """,
            (site_id,),
        )
        return cur.rowcount

    def get(self, doc_id: int) -> Document | None:
        row = self.conn.execute("SELECT * FROM document WHERE id = ?", (doc_id,)).fetchone()
        return _row_to_document(row) if row else None

    def get_by_url(self, site_id: int, pdf_url: str) -> Document | None:
        row = self.conn.execute(
            "SELECT * FROM document WHERE site_id = ? AND pdf_url = ?", (site_id, pdf_url)
        ).fetchone()
        return _row_to_document(row) if row else None

    def list(
        self,
        site_id: int | None = None,
        status: DocStatus | None = None,
        assignee_email: str | None = None,
        needs_triage: bool = False,
    ) -> list[Document]:
        sql = "SELECT * FROM document WHERE 1=1"
        params: list = []
        if site_id is not None:
            sql += " AND site_id = ?"
            params.append(site_id)
        if status is not None:
            sql += " AND status = ?"
            params.append(status.value)
        if assignee_email is not None:
            sql += " AND assignee_email = ? COLLATE NOCASE"
            params.append(assignee_email)
        if needs_triage:
            sql += " AND disposition IS NULL AND status IN ('discovered', 'verified')"
        sql += " ORDER BY id"
        return [_row_to_document(r) for r in self.conn.execute(sql, params).fetchall()]

    def set_status(self, doc_id: int, status: DocStatus) -> None:
        """Raw status write. Use lifecycle.advance() -- it validates the
        transition and writes the audit event; this is its storage arm."""
        self.conn.execute(
            "UPDATE document SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status.value, doc_id),
        )

    def set_disposition(
        self, doc_id: int, disposition: Disposition, reason: str | None
    ) -> None:
        self.conn.execute(
            "UPDATE document SET disposition = ?, disposition_reason = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (disposition.value, reason, doc_id),
        )

    def set_fields(self, doc_id: int, **fields: Any) -> dict[str, Any]:
        """Update workflow metadata columns. Rejects unknown/protected columns
        (status/disposition go through their dedicated paths). Returns the
        fields actually written (for the audit event)."""
        unknown = set(fields) - _SETTABLE
        if unknown:
            raise ValueError(f"not settable: {sorted(unknown)}")
        if not fields:
            return {}
        cols, params = [], []
        for key, val in fields.items():
            if isinstance(val, bool):
                val = int(val)
            cols.append(f"{key} = ?")
            params.append(val)
        params.append(doc_id)
        self.conn.execute(
            f"UPDATE document SET {', '.join(cols)}, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            params,
        )
        return fields

    def status_counts(self, site_id: int | None = None) -> dict[str, int]:
        sql = "SELECT status, COUNT(*) AS n FROM document"
        params: tuple = ()
        if site_id is not None:
            sql += " WHERE site_id = ?"
            params = (site_id,)
        sql += " GROUP BY status"
        return {r["status"]: r["n"] for r in self.conn.execute(sql, params).fetchall()}


class ChecklistRepository(BaseRepository):
    def instantiate(self, document_id: int, prompts: list[str]) -> int:
        """Create the checklist from a playbook template. No-op if items exist
        (a re-claimed document keeps its answered progress)."""
        existing = self.conn.execute(
            "SELECT COUNT(*) FROM checklist_item WHERE document_id = ?", (document_id,)
        ).fetchone()[0]
        if existing:
            return 0
        self.conn.executemany(
            "INSERT INTO checklist_item (document_id, step_no, prompt) VALUES (?, ?, ?)",
            [(document_id, i, p) for i, p in enumerate(prompts, 1)],
        )
        return len(prompts)

    def list_for(self, document_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM checklist_item WHERE document_id = ? ORDER BY step_no",
            (document_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def answer(self, document_id: int, step_no: int, answer: str, by: str) -> bool:
        if answer not in ("yes", "no", "na"):
            raise ValueError("answer must be yes | no | na")
        cur = self.conn.execute(
            """
            UPDATE checklist_item
            SET answer = ?, answered_by = ?, answered_at = CURRENT_TIMESTAMP
            WHERE document_id = ? AND step_no = ?
            """,
            (answer, by, document_id, step_no),
        )
        return cur.rowcount > 0

    def gate(self, document_id: int) -> dict:
        """AED COP acceptance gate: complete = every item yes or na; a single
        'no' (or unanswered item) blocks."""
        items = self.list_for(document_id)
        unanswered = [i["step_no"] for i in items if i["answer"] is None]
        noes = [i["step_no"] for i in items if i["answer"] == "no"]
        return {
            "total": len(items),
            "unanswered": unanswered,
            "blocked_by_no": noes,
            "complete": bool(items) and not unanswered and not noes,
        }


class EventRepository(BaseRepository):
    """Append-only audit trail. No update or delete methods by design."""

    def add(
        self,
        entity_type: str,
        entity_id: int,
        action: str,
        actor: str,
        detail: dict | None = None,
        authorized_by: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO event (entity_type, entity_id, action, actor, authorized_by, detail_json)
            VALUES (?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                entity_type,
                entity_id,
                action,
                actor,
                authorized_by,
                json.dumps(detail, ensure_ascii=False) if detail else None,
            ),
        )
        return int(cur.fetchone()[0])

    def list_for(self, entity_type: str, entity_id: int) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT * FROM event WHERE entity_type = ? AND entity_id = ?
            ORDER BY id
            """,
            (entity_type, entity_id),
        ).fetchall()
        out = []
        for r in rows:
            rec = dict(r)
            rec["detail"] = json.loads(rec.pop("detail_json")) if rec.get("detail_json") else {}
            out.append(rec)
        return out
