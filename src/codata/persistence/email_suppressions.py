# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class EmailSuppressionsMixin:
    def email_suppressions(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM email_suppressions ORDER BY id DESC"
        ).fetchall()
        return [dict(row) for row in rows]

    def add_email_suppression(
        self,
        email: str,
        *,
        reason: str = "",
        source: str = "manual",
        created_by: int | None = None,
    ) -> dict[str, Any]:
        normalized = normalize_email_address(email)
        now = utc_now()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO email_suppressions
                (email, email_normalized, reason, source, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(email_normalized) DO UPDATE SET
                    reason = excluded.reason, source = excluded.source
                """,
                (
                    str(email).strip(),
                    normalized,
                    str(reason or "")[:200],
                    str(source or "manual")[:40],
                    created_by,
                    now,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM email_suppressions WHERE email_normalized = ?",
                (normalized,),
            ).fetchone()
        return dict(row) if row else {}

    def delete_email_suppression(self, suppression_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM email_suppressions WHERE id = ?", (int(suppression_id),)
            )
        return cur.rowcount > 0

    def email_is_suppressed(self, email: str) -> bool:
        normalized = normalize_email_address(email)
        row = self._conn.execute(
            "SELECT 1 FROM email_suppressions WHERE email_normalized = ? LIMIT 1",
            (normalized,),
        ).fetchone()
        return bool(row)
