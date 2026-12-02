# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class UsersMixin:
    def create_user(
        self,
        username: str,
        password_hash: str | None,
        role: str = "member",
        auth_source: str = "password",
        external_id: str | None = None,
        can_collect: bool = False,
        can_edit_leads: bool = False,
        can_send_email: bool = False,
        must_change_password: bool = False,
    ) -> int:
        now = utc_now()
        try:
            with self._conn:
                cur = self._conn.execute(
                    """
                    INSERT INTO users
                    (username, password_hash, auth_source, external_id, role, disabled,
                     can_collect, can_edit_leads, can_send_email, must_change_password,
                     created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        username,
                        password_hash,
                        auth_source,
                        external_id,
                        role,
                        1 if can_collect else 0,
                        1 if can_edit_leads else 0,
                        1 if can_send_email else 0,
                        1 if must_change_password else 0,
                        now,
                        now,
                    ),
                )
            return int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ValueError("用户名已存在") from exc

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
            (username,),
        ).fetchone()
        return dict(row) if row else None

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT id, username, role, disabled, can_collect, can_edit_leads,
                   can_send_email, must_change_password, auth_source, created_at,
                   updated_at, last_login_at
            FROM users ORDER BY id ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def count_users(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"])

    def count_active_admins(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND disabled = 0"
        ).fetchone()
        return int(row["n"])

    def update_user(
        self,
        user_id: int,
        role: str | None = None,
        disabled: bool | None = None,
        password_hash: str | None = None,
        can_collect: bool | None = None,
        can_edit_leads: bool | None = None,
        can_send_email: bool | None = None,
        must_change_password: bool | None = None,
    ) -> None:
        updates: dict[str, Any] = {"updated_at": utc_now()}
        if role is not None:
            updates["role"] = role
        if disabled is not None:
            updates["disabled"] = 1 if disabled else 0
        if password_hash is not None:
            updates["password_hash"] = password_hash
        if can_collect is not None:
            updates["can_collect"] = 1 if can_collect else 0
        if can_edit_leads is not None:
            updates["can_edit_leads"] = 1 if can_edit_leads else 0
        if can_send_email is not None:
            updates["can_send_email"] = 1 if can_send_email else 0
        if must_change_password is not None:
            updates["must_change_password"] = 1 if must_change_password else 0
        sets = ", ".join(f"{key} = ?" for key in updates)
        with self._conn:
            self._conn.execute(f"UPDATE users SET {sets} WHERE id = ?", [*updates.values(), user_id])

    def update_user_with_admin_guard(
        self,
        user_id: int,
        role: str | None = None,
        disabled: bool | None = None,
        can_collect: bool | None = None,
        can_edit_leads: bool | None = None,
        can_send_email: bool | None = None,
    ) -> None:
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            target = self._conn.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if not target:
                raise ValueError("用户不存在")
            removes_admin = target["role"] == "admin" and (
                bool(disabled) or (role is not None and role != "admin")
            )
            if removes_admin:
                count = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND disabled = 0"
                ).fetchone()["n"]
                if int(count) <= 1:
                    raise ValueError("至少保留一个可用管理员")
            updates: dict[str, Any] = {"updated_at": utc_now()}
            if role is not None:
                updates["role"] = role
            if disabled is not None:
                updates["disabled"] = 1 if disabled else 0
            if can_collect is not None:
                updates["can_collect"] = 1 if can_collect else 0
            if can_edit_leads is not None:
                updates["can_edit_leads"] = 1 if can_edit_leads else 0
            if can_send_email is not None:
                updates["can_send_email"] = 1 if can_send_email else 0
            sets = ", ".join(f"{key} = ?" for key in updates)
            self._conn.execute(
                f"UPDATE users SET {sets} WHERE id = ?",
                [*updates.values(), user_id],
            )
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def update_last_login(self, user_id: int) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
                (utc_now(), utc_now(), user_id),
            )

    def create_session(
        self,
        user_id: int,
        token_hash: str,
        csrf_token: str,
        expires_at: str,
        ip: str | None,
        user_agent: str | None,
    ) -> None:
        now = utc_now()
        with self._conn:
            self._conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            self._conn.execute(
                """
                INSERT INTO sessions
                (token_hash, user_id, csrf_token, created_at, expires_at, last_seen, ip, user_agent)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (token_hash, user_id, csrf_token, now, expires_at, now, ip, user_agent),
            )
            self._conn.execute(
                """
                DELETE FROM sessions
                WHERE user_id = ?
                  AND token_hash NOT IN (
                      SELECT token_hash FROM sessions
                      WHERE user_id = ?
                      ORDER BY created_at DESC
                      LIMIT 20
                  )
                """,
                (user_id, user_id),
            )

    def get_session(self, token_hash: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE token_hash = ? AND expires_at > ?",
            (token_hash, utc_now()),
        ).fetchone()
        if not row:
            return None
        try:
            last_seen = datetime.fromisoformat(str(row["last_seen"]))
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            stale = datetime.now(timezone.utc) - last_seen > timedelta(minutes=5)
        except (TypeError, ValueError):
            stale = True
        if stale:
            with self._conn:
                self._conn.execute(
                    "UPDATE sessions SET last_seen = ? WHERE token_hash = ?",
                    (utc_now(), token_hash),
                )
        user = self._conn.execute(
            "SELECT id, username, role, disabled, can_collect, can_edit_leads, can_send_email, "
            "must_change_password, auth_source, created_at, updated_at, last_login_at "
            "FROM users WHERE id = ? AND disabled = 0",
            (row["user_id"],),
        ).fetchone()
        if not user:
            return None
        return {"session": dict(row), "user": dict(user)}

    def delete_session(self, token_hash: str) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, user_id: int, except_token_hash: str | None = None) -> int:
        with self._conn:
            if except_token_hash:
                cur = self._conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?",
                    (user_id, except_token_hash),
                )
            else:
                cur = self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return max(0, cur.rowcount)
