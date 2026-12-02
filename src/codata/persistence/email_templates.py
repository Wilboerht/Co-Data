# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class EmailTemplatesMixin:
    def email_templates_for_user(self, user_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM email_templates
            WHERE scope = 'shared' OR owner_user_id = ?
            ORDER BY CASE WHEN scope = 'shared' THEN 0 ELSE 1 END,
                     is_default DESC, updated_at DESC, id DESC
            """,
            (int(user_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_email_template_record(self, template_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM email_templates WHERE id = ?", (int(template_id),)
        ).fetchone()
        return dict(row) if row else None

    def _ensure_shared_email_template(self) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM email_templates WHERE scope = 'shared' "
            "ORDER BY is_default DESC, id ASC LIMIT 1"
        ).fetchone()
        if row:
            return dict(row)
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO email_templates "
                "(name, subject, body, scope, owner_user_id, is_default, "
                "created_by, created_at, updated_at) "
                "VALUES ('默认模板', '', '', 'shared', NULL, 1, NULL, ?, ?)",
                (now, now),
            )
        return self.get_email_template_record(int(cur.lastrowid)) or {}

    def get_default_email_template(self, user_id: int | None = None) -> dict[str, Any]:
        if user_id is not None:
            row = self._conn.execute(
                "SELECT * FROM email_templates WHERE scope = 'personal' "
                "AND owner_user_id = ? AND is_default = 1 "
                "ORDER BY updated_at DESC, id DESC LIMIT 1",
                (int(user_id),),
            ).fetchone()
            if row:
                return dict(row)
        row = self._conn.execute(
            "SELECT * FROM email_templates WHERE scope = 'shared' "
            "AND is_default = 1 ORDER BY updated_at DESC, id DESC LIMIT 1"
        ).fetchone()
        if row:
            return dict(row)
        if user_id is not None:
            row = self._conn.execute(
                "SELECT * FROM email_templates WHERE scope = 'personal' "
                "AND owner_user_id = ? ORDER BY updated_at DESC, id DESC LIMIT 1",
                (int(user_id),),
            ).fetchone()
            if row:
                return dict(row)
        return self._ensure_shared_email_template()


    def _clear_template_defaults_locked(
        self, *, scope: str, owner_user_id: int | None
    ) -> None:
        self._conn.execute(
            "UPDATE email_templates SET is_default = 0 "
            "WHERE scope = ? AND COALESCE(owner_user_id, 0) = COALESCE(?, 0)",
            (scope, owner_user_id),
        )

    def create_email_template(
        self,
        *,
        name: str,
        subject: str,
        body: str,
        scope: str,
        owner_user_id: int | None,
        is_default: bool,
        created_by: int | None,
    ) -> dict[str, Any]:
        scope = "personal" if str(scope) == "personal" else "shared"
        if scope == "personal" and owner_user_id is None:
            raise ValueError("个人模板必须指定用户")
        now = utc_now()
        with self._conn:
            default = bool(is_default)
            if default:
                self._clear_template_defaults_locked(
                    scope=scope, owner_user_id=owner_user_id
                )
            cur = self._conn.execute(
                "INSERT INTO email_templates "
                "(name, subject, body, scope, owner_user_id, is_default, "
                "created_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(name or "").strip()[:80] or "未命名模板",
                    str(subject or "")[:200],
                    str(body or ""),
                    scope,
                    owner_user_id,
                    1 if default else 0,
                    created_by,
                    now,
                    now,
                ),
            )
        return self.get_email_template_record(int(cur.lastrowid)) or {}

    def update_email_template_record(
        self,
        template_id: int,
        *,
        name: str,
        subject: str,
        body: str,
        updated_by: int | None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._conn:
            self._conn.execute(
                "UPDATE email_templates SET name = ?, subject = ?, body = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    str(name or "").strip()[:80] or "未命名模板",
                    str(subject or "")[:200],
                    str(body or ""),
                    now,
                    int(template_id),
                ),
            )
        return self.get_email_template_record(template_id) or {}


    def set_default_email_template(self, template_id: int) -> dict[str, Any]:
        row = self.get_email_template_record(template_id)
        if not row:
            raise ValueError("模板不存在")
        scope = str(row.get("scope") or "shared")
        owner = row.get("owner_user_id")
        with self._conn:
            self._clear_template_defaults_locked(
                scope=scope, owner_user_id=owner if scope == "personal" else None
            )
            self._conn.execute(
                "UPDATE email_templates SET is_default = 1, updated_at = ? "
                "WHERE id = ?",
                (utc_now(), int(template_id)),
            )
        return self.get_email_template_record(template_id) or {}

    def delete_email_template(self, template_id: int) -> None:
        row = self.get_email_template_record(template_id)
        if not row:
            raise ValueError("模板不存在")
        if bool(row.get("is_default")):
            raise ValueError("默认模板不能删除，请先把其他模板设为默认")
        with self._conn:
            self._conn.execute(
                "DELETE FROM email_templates WHERE id = ?", (int(template_id),)
            )
