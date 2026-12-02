# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class EmailSignatureMixin:
    def get_email_signature(self) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM email_signature WHERE id = 1"
        ).fetchone()
        if row:
            return dict(row)
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO email_signature (id) VALUES (1)"
            )
        row = self._conn.execute(
            "SELECT * FROM email_signature WHERE id = 1"
        ).fetchone()
        return dict(row) if row else {}

    def update_email_signature(
        self, *, updated_by: int | None = None, **fields: Any
    ) -> dict[str, Any]:
        allowed = {
            "enabled",
            "brand_name",
            "tagline",
            "website",
            "contact_email",
            "contact_phone",
            "contact_wechat",
            "address",
            "footer_text",
            "accent_color",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_email_signature()
        updates["updated_by"] = updated_by
        updates["updated_at"] = utc_now()
        sets = ", ".join(f"{key} = ?" for key in updates)
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO email_signature (id) VALUES (1)"
            )
            self._conn.execute(
                f"UPDATE email_signature SET {sets} WHERE id = 1",
                [*updates.values()],
            )
        return self.get_email_signature()

    def set_email_signature_logo(
        self,
        *,
        logo_path: str,
        logo_content_type: str,
        updated_by: int | None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO email_signature (id) VALUES (1)"
            )
            self._conn.execute(
                "UPDATE email_signature SET logo_path = ?, logo_content_type = ?, "
                "updated_by = ?, updated_at = ? WHERE id = 1",
                (logo_path, logo_content_type, updated_by, now),
            )
        return self.get_email_signature()

    def clear_email_signature_logo(self, *, updated_by: int | None) -> dict[str, Any]:
        now = utc_now()
        with self._conn:
            self._conn.execute(
                "UPDATE email_signature SET logo_path = '', logo_content_type = '', "
                "updated_by = ?, updated_at = ? WHERE id = 1",
                (updated_by, now),
            )
        return self.get_email_signature()
