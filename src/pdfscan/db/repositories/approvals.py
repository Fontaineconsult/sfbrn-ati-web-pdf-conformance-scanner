"""Repository for staged (two-phase) agent actions awaiting human approval."""

from __future__ import annotations

import json

from pdfscan.db.repositories.base import BaseRepository


class ApprovalRepository(BaseRepository):
    def create(self, action_type: str, payload: dict, requested_by: str) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO pending_approval (action_type, payload_json, requested_by)
            VALUES (?, ?, ?) RETURNING id
            """,
            (action_type, json.dumps(payload, ensure_ascii=False), requested_by),
        )
        return int(cur.fetchone()[0])

    def get(self, approval_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM pending_approval WHERE id = ?", (approval_id,)
        ).fetchone()
        if row is None:
            return None
        rec = dict(row)
        rec["payload"] = json.loads(rec.pop("payload_json"))
        return rec

    def list(self, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM pending_approval"
        params: tuple = ()
        if status is not None:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY id"
        out = []
        for row in self.conn.execute(sql, params).fetchall():
            rec = dict(row)
            rec["payload"] = json.loads(rec.pop("payload_json"))
            out.append(rec)
        return out

    def resolve(
        self, approval_id: int, status: str, resolved_by: str, note: str | None = None
    ) -> bool:
        """Mark resolved; only a still-pending row can be resolved (returns False
        otherwise, so double-approval is impossible)."""
        cur = self.conn.execute(
            """
            UPDATE pending_approval
            SET status = ?, resolved_by = ?, resolution_note = ?,
                resolved_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'pending'
            """,
            (status, resolved_by, note, approval_id),
        )
        return cur.rowcount > 0
