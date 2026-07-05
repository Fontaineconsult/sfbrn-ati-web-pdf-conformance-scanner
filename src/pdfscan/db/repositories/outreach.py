"""Repository for the owner-outreach CRM (threads, messages, doc links)."""

from __future__ import annotations

from pdfscan.db.repositories.base import BaseRepository


class OutreachRepository(BaseRepository):
    # -- threads -----------------------------------------------------------------
    def create_thread(
        self,
        subject: str,
        *,
        site_id: int | None = None,
        owner_id: int | None = None,
        person_id: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO outreach_thread (site_id, owner_id, person_id, subject)
            VALUES (?, ?, ?, ?) RETURNING id
            """,
            (site_id, owner_id, person_id, subject),
        )
        return int(cur.fetchone()[0])

    def get_thread(self, thread_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM outreach_thread WHERE id = ?", (thread_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_threads(
        self,
        *,
        site_id: int | None = None,
        status: str | None = None,
        due_by: str | None = None,
    ) -> list[dict]:
        sql = "SELECT * FROM outreach_thread WHERE 1=1"
        params: list = []
        if site_id is not None:
            sql += " AND site_id = ?"
            params.append(site_id)
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if due_by is not None:
            sql += " AND status != 'closed' AND next_action_at IS NOT NULL AND next_action_at <= ?"
            params.append(due_by)
        sql += " ORDER BY next_action_at IS NULL, next_action_at, id"
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def update_thread(self, thread_id: int, **fields) -> None:
        allowed = {"status", "escalation_level", "next_action_at", "person_id"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"not settable: {sorted(unknown)}")
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE outreach_thread SET {cols} WHERE id = ?",
            (*fields.values(), thread_id),
        )

    # -- messages ----------------------------------------------------------------
    def add_message(
        self,
        thread_id: int,
        *,
        direction: str,
        recipient: str | None = None,
        template: str | None = None,
        body: str | None = None,
        status: str = "draft",
        respond_by: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO outreach_message
                (thread_id, direction, recipient, template, body, status, respond_by)
            VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (thread_id, direction, recipient, template, body, status, respond_by),
        )
        return int(cur.fetchone()[0])

    def get_message(self, message_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM outreach_message WHERE id = ?", (message_id,)
        ).fetchone()
        return dict(row) if row else None

    def messages_for(self, thread_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM outreach_message WHERE thread_id = ? ORDER BY id", (thread_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_sent(self, message_id: int, respond_by: str | None) -> None:
        self.conn.execute(
            """
            UPDATE outreach_message
            SET status = 'sent', sent_at = CURRENT_TIMESTAMP, respond_by = ?
            WHERE id = ?
            """,
            (respond_by, message_id),
        )

    # -- document links ------------------------------------------------------------
    def link_documents(self, thread_id: int, document_ids: list[int]) -> None:
        self.conn.executemany(
            """
            INSERT INTO thread_document (thread_id, document_id) VALUES (?, ?)
            ON CONFLICT(thread_id, document_id) DO NOTHING
            """,
            [(thread_id, d) for d in document_ids],
        )

    def documents_for(self, thread_id: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT document_id FROM thread_document WHERE thread_id = ? ORDER BY document_id",
            (thread_id,),
        ).fetchall()
        return [r["document_id"] for r in rows]

    def threads_for_document(self, document_id: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT thread_id FROM thread_document WHERE document_id = ? ORDER BY thread_id",
            (document_id,),
        ).fetchall()
        return [r["thread_id"] for r in rows]
