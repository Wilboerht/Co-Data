# ruff: noqa: F403, F405
from __future__ import annotations

from zoneinfo import ZoneInfo

from .common import *  # noqa: F401,F403


class EmailAccountsMixin:
    def create_email_account(
        self,
        *,
        scope: str,
        owner_user_id: int | None,
        label: str,
        from_name: str,
        from_email: str,
        reply_to: str,
        host: str,
        port: int,
        security: str,
        username: str,
        password_encrypted: str,
        key_fingerprint: str,
        daily_limit: int,
        auth_method: str = "password",
        oauth_tenant_id: str = "",
        oauth_client_id: str = "",
        min_interval_seconds: int = 60,
        template_subject: str = "",
        template_body: str = "",
        sender_title: str = "",
        sender_wechat: str = "",
        sender_contact_name: str = "",
        timezone: str = "Asia/Shanghai",
        window_start: str = "09:00",
        window_end: str = "18:00",
        weekdays: str = "[1,2,3,4,5]",
        jitter_seconds: int = 30,
        auto_mark_contacted: bool = True,
        created_by: int | None,
    ) -> int:
        scope = str(scope or "personal").strip().lower()
        if scope not in EMAIL_ACCOUNT_SCOPES:
            raise ValueError("发件账号范围无效")
        security = str(security or "starttls").strip().lower()
        if security not in EMAIL_SECURITY_MODES:
            raise ValueError("SMTP 加密方式无效")
        if scope == "personal" and owner_user_id is None:
            raise ValueError("个人发件账号必须指定所属用户")
        host = str(host or "").strip().lower()
        if not host or any(ch in host for ch in " \r\n/:"):
            raise ValueError("SMTP 主机格式不正确")
        try:
            port = int(port)
        except (TypeError, ValueError) as exc:
            raise ValueError("SMTP 端口无效") from exc
        if port < 1 or port > 65535:
            raise ValueError("SMTP 端口无效")
        normalized_from = normalize_email_address(from_email)
        normalized_reply = (
            normalize_email_address(reply_to) if str(reply_to or "").strip() else ""
        )
        username = str(username or "").strip()
        if not username:
            raise ValueError("SMTP 用户名不能为空")
        if not password_encrypted:
            raise ValueError("SMTP 密码或客户端密钥不能为空")
        auth_method = str(auth_method or "password").strip().lower()
        if auth_method not in {"password", "microsoft_oauth"}:
            raise ValueError("SMTP 认证方式无效")
        limit = max(0, min(500, int(daily_limit or 0)))
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO email_accounts
                (scope, owner_user_id, label, from_name, from_email, reply_to,
                 host, port, security, username, password_encrypted,
                 key_fingerprint, auth_method, oauth_tenant_id, oauth_client_id,
                 daily_limit, min_interval_seconds,
                 template_subject, template_body, sender_title, sender_wechat,
                 sender_contact_name, timezone, window_start, window_end, weekdays, jitter_seconds,
                 auto_mark_contacted, enabled, created_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    scope,
                    int(owner_user_id) if owner_user_id is not None else None,
                    str(label or "").strip()[:80],
                    str(from_name or "").strip()[:80],
                    normalized_from,
                    normalized_reply,
                    host,
                    port,
                    security,
                    username[:200],
                    password_encrypted,
                    str(key_fingerprint or ""),
                    auth_method,
                    str(oauth_tenant_id or "").strip()[:100],
                    str(oauth_client_id or "").strip()[:100],
                    limit,
                    max(1, min(3600, int(min_interval_seconds or 60))),
                    str(template_subject or "").strip()[:200],
                    str(template_body or ""),
                    str(sender_title or "").strip()[:80],
                    str(sender_wechat or "").strip()[:80],
                    str(sender_contact_name or "").strip()[:80],
                    str(timezone or "Asia/Shanghai")[:64],
                    str(window_start or "09:00"),
                    str(window_end or "18:00"),
                    str(weekdays or "[1,2,3,4,5]"),
                    max(0, min(600, int(jitter_seconds or 0))),
                    1 if auto_mark_contacted else 0,
                    created_by,
                    now,
                    now,
                ),
            )
        return int(cur.lastrowid)

    def list_email_accounts(self, user_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT *,
                   (SELECT COUNT(*) FROM email_campaigns c
                    WHERE c.account_id = email_accounts.id AND c.status = 'paused')
                       AS paused_campaigns,
                   (SELECT COUNT(*) FROM email_campaigns c
                    WHERE c.account_id = email_accounts.id AND c.status = 'paused'
                      AND c.paused_reason LIKE '发件账号认证失败%')
                       AS recoverable_campaigns
            FROM email_accounts
            WHERE scope = 'shared' OR owner_user_id = ?
            ORDER BY CASE scope WHEN 'shared' THEN 0 ELSE 1 END, id
            """,
            (int(user_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_email_account(self, account_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM email_accounts WHERE id = ?", (int(account_id),)
        ).fetchone()
        return dict(row) if row else None

    def count_email_accounts(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM email_accounts"
        ).fetchone()
        return int(row["n"] or 0)

    def update_email_account(self, account_id: int, **fields: Any) -> None:
        allowed = {
            "label",
            "from_name",
            "from_email",
            "reply_to",
            "host",
            "port",
            "security",
            "username",
            "password_encrypted",
            "key_fingerprint",
            "auth_method",
            "oauth_tenant_id",
            "oauth_client_id",
            "daily_limit",
            "min_interval_seconds",
            "template_subject",
            "template_body",
            "sender_title",
            "sender_wechat",
            "sender_contact_name",
            "timezone",
            "window_start",
            "window_end",
            "weekdays",
            "jitter_seconds",
            "auto_mark_contacted",
            "enabled",
            "last_test_at",
            "last_test_error",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return
        if "from_email" in updates:
            updates["from_email"] = normalize_email_address(updates["from_email"])
        if "reply_to" in updates:
            updates["reply_to"] = (
                normalize_email_address(updates["reply_to"])
                if str(updates["reply_to"] or "").strip()
                else ""
            )
        if "security" in updates:
            security = str(updates["security"] or "starttls").strip().lower()
            if security not in EMAIL_SECURITY_MODES:
                raise ValueError("SMTP 加密方式无效")
            updates["security"] = security
        if "auth_method" in updates:
            auth_method = str(updates["auth_method"] or "password").strip().lower()
            if auth_method not in {"password", "microsoft_oauth"}:
                raise ValueError("SMTP 认证方式无效")
            updates["auth_method"] = auth_method
        for name in ("oauth_tenant_id", "oauth_client_id"):
            if name in updates:
                updates[name] = str(updates[name] or "").strip()[:100]
        if "port" in updates:
            port = int(updates["port"])
            if port < 1 or port > 65535:
                raise ValueError("SMTP 端口无效")
            updates["port"] = port
        if "host" in updates:
            host = str(updates["host"] or "").strip().lower()
            if not host or any(ch in host for ch in " \r\n/:"):
                raise ValueError("SMTP 主机格式不正确")
            updates["host"] = host
        if "daily_limit" in updates:
            updates["daily_limit"] = max(
                0, min(500, int(updates["daily_limit"] or 0))
            )
        if "min_interval_seconds" in updates:
            updates["min_interval_seconds"] = max(
                1, min(3600, int(updates["min_interval_seconds"] or 60))
            )
        if "template_subject" in updates:
            updates["template_subject"] = str(
                updates["template_subject"] or ""
            ).strip()[:200]
        if "template_body" in updates:
            updates["template_body"] = str(updates["template_body"] or "")
        if "sender_title" in updates:
            updates["sender_title"] = str(updates["sender_title"] or "").strip()[:80]
        if "sender_wechat" in updates:
            updates["sender_wechat"] = str(updates["sender_wechat"] or "").strip()[:80]
        if "sender_contact_name" in updates:
            updates["sender_contact_name"] = str(
                updates["sender_contact_name"] or ""
            ).strip()[:80]
        if "timezone" in updates:
            updates["timezone"] = str(
                updates["timezone"] or "Asia/Shanghai"
            )[:64]
        if "window_start" in updates:
            updates["window_start"] = str(updates["window_start"] or "09:00")
        if "window_end" in updates:
            updates["window_end"] = str(updates["window_end"] or "18:00")
        if "weekdays" in updates:
            updates["weekdays"] = str(updates["weekdays"] or "[1,2,3,4,5]")
        if "jitter_seconds" in updates:
            updates["jitter_seconds"] = max(
                0, min(600, int(updates["jitter_seconds"] or 0))
            )
        if "username" in updates:
            updates["username"] = str(updates["username"] or "").strip()[:200]
        if "auto_mark_contacted" in updates:
            updates["auto_mark_contacted"] = 1 if updates["auto_mark_contacted"] else 0
        connection_fields = {
            "from_email",
            "host",
            "port",
            "security",
            "username",
            "password_encrypted",
            "auth_method",
            "oauth_tenant_id",
            "oauth_client_id",
        }
        existing = self._conn.execute(
            "SELECT * FROM email_accounts WHERE id = ?", (int(account_id),)
        ).fetchone()
        if not existing:
            raise ValueError("发件账号不存在")
        connection_changed = False
        for key in list(updates):
            if key not in connection_fields:
                continue
            if key == "password_encrypted":
                connection_changed = True
                continue
            old_value = existing[key]
            new_value = updates[key]
            if key == "port":
                same = int(old_value or 0) == int(new_value)
            else:
                same = str(old_value or "") == str(new_value or "")
            if same:
                updates.pop(key)
            else:
                connection_changed = True
        if connection_changed:
            updates.update(
                last_test_at=None,
                last_test_error="",
                auth_failed_at=None,
                auth_error="",
            )
        updates["updated_at"] = utc_now()
        sets = ", ".join(f"{key} = ?" for key in updates)
        with self._conn:
            cur = self._conn.execute(
                f"UPDATE email_accounts SET {sets} WHERE id = ?",
                [*updates.values(), int(account_id)],
            )
        if cur.rowcount == 0:
            raise ValueError("发件账号不存在")

    def mark_email_account_test(self, account_id: int, error: str | None) -> None:
        now = utc_now()
        with self._conn:
            self._conn.execute(
                "UPDATE email_accounts SET last_test_at = ?, last_test_error = ?, "
                "updated_at = ? WHERE id = ?",
                (now, (error or "")[:500], now, int(account_id)),
            )

    def delete_email_account(self, account_id: int) -> None:
        with self._conn:
            used = self._conn.execute(
                "SELECT 1 FROM email_campaigns WHERE account_id = ? LIMIT 1",
                (int(account_id),),
            ).fetchone()
            if used:
                raise ValueError("该账号已被发件任务使用，请改为停用而不是删除")
            cur = self._conn.execute(
                "DELETE FROM email_accounts WHERE id = ?", (int(account_id),)
            )
        if cur.rowcount == 0:
            raise ValueError("发件账号不存在")

    def creator_emails(self, platform: str, user_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM creator_emails WHERE platform = ? AND user_id = ? "
            "ORDER BY is_primary DESC, id ASC",
            (platform, user_id),
        ).fetchall()
        return [dict(row) for row in rows]

    def _add_creator_email_locked(
        self,
        platform: str,
        user_id: str,
        email: str,
        *,
        label: str = "",
        is_primary: bool = False,
        source: str = "manual",
        created_by: int | None = None,
    ) -> dict[str, Any]:
        creator = self._conn.execute(
            "SELECT 1 FROM creators WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        if not creator:
            raise ValueError("达人不存在")
        normalized = normalize_email_address(email)
        now = utc_now()
        existing = self._conn.execute(
            "SELECT COUNT(*) AS n FROM creator_emails "
            "WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        primary = bool(is_primary) or int(existing["n"] or 0) == 0
        if primary:
            self._conn.execute(
                "UPDATE creator_emails SET is_primary = 0 WHERE platform = ? AND user_id = ?",
                (platform, user_id),
            )
        self._conn.execute(
            """
            INSERT INTO creator_emails
            (platform, user_id, email, email_normalized, label, source,
             is_primary, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, user_id, email_normalized) DO UPDATE SET
                label = COALESCE(NULLIF(excluded.label, ''), creator_emails.label),
                is_primary = CASE
                    WHEN excluded.is_primary = 1 THEN 1
                    ELSE creator_emails.is_primary
                END,
                updated_at = excluded.updated_at
            """,
            (
                platform,
                user_id,
                str(email).strip(),
                normalized,
                str(label or "").strip()[:80],
                str(source or "manual")[:40],
                1 if primary else 0,
                created_by,
                now,
                now,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM creator_emails WHERE platform = ? AND user_id = ? "
            "AND email_normalized = ?",
            (platform, user_id, normalized),
        ).fetchone()
        return dict(row) if row else {}

    def add_creator_email(
        self,
        platform: str,
        user_id: str,
        email: str,
        *,
        label: str = "",
        is_primary: bool = False,
        source: str = "manual",
        created_by: int | None = None,
    ) -> dict[str, Any]:
        with self.transaction():
            return self._add_creator_email_locked(
                platform,
                user_id,
                email,
                label=label,
                is_primary=is_primary,
                source=source,
                created_by=created_by,
            )

    def delete_creator_email(self, email_id: int) -> dict[str, Any] | None:
        with self.transaction():
            row = self._conn.execute(
                "SELECT * FROM creator_emails WHERE id = ?", (int(email_id),)
            ).fetchone()
            if not row:
                return None
            if not is_visible_platform(row["platform"]):
                return None
            self._conn.execute(
                "DELETE FROM creator_emails WHERE id = ?", (int(email_id),)
            )
            if row["is_primary"]:
                replacement = self._conn.execute(
                    "SELECT id FROM creator_emails WHERE platform = ? AND user_id = ? "
                    "ORDER BY id ASC LIMIT 1",
                    (row["platform"], row["user_id"]),
                ).fetchone()
                if replacement:
                    self._conn.execute(
                        "UPDATE creator_emails SET is_primary = 1, updated_at = ? WHERE id = ?",
                        (utc_now(), int(replacement["id"])),
                    )
        return dict(row)

    def set_primary_creator_email(self, email_id: int) -> dict[str, Any] | None:
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM creator_emails WHERE id = ?", (int(email_id),)
            ).fetchone()
            if not row:
                return None
            if not is_visible_platform(row["platform"]):
                return None
            self._conn.execute(
                "UPDATE creator_emails SET is_primary = 0 WHERE platform = ? AND user_id = ?",
                (row["platform"], row["user_id"]),
            )
            self._conn.execute(
                "UPDATE creator_emails SET is_primary = 1, updated_at = ? WHERE id = ?",
                (utc_now(), int(email_id)),
            )
        updated = self._conn.execute(
            "SELECT * FROM creator_emails WHERE id = ?", (int(email_id),)
        ).fetchone()
        return dict(updated) if updated else None

    def _creator_primary_email_locked(
        self, platform: str, user_id: str
    ) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM creator_emails WHERE platform = ? AND user_id = ? "
            "ORDER BY is_primary DESC, id ASC LIMIT 1",
            (platform, user_id),
        ).fetchone()
        return dict(row) if row else None

    def resolve_email_unknown(
        self,
        recipient_id: int,
        *,
        delivered: bool,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction():
            row = self._conn.execute(
                """
                SELECT r.*, c.auto_mark_contacted, c.name AS campaign_name,
                       c.created_by AS campaign_created_by,
                       c.timezone AS campaign_timezone,
                       a.timezone AS account_timezone
                FROM email_recipients r
                JOIN email_campaigns c ON c.id = r.campaign_id
                LEFT JOIN email_accounts a ON a.id = c.account_id
                WHERE r.id = ?
                """,
                (int(recipient_id),),
            ).fetchone()
            if not row:
                raise ValueError("收件人不存在")
            if not (
                str(row["status"]) == "failed"
                and str(row["error_code"] or "") == "unknown"
            ):
                raise ValueError("只有发送结果未知的邮件可以确认")
            if delivered:
                try:
                    account_tz = ZoneInfo(
                        str(
                            row["account_timezone"]
                            or row["campaign_timezone"]
                            or "Asia/Shanghai"
                        )
                    )
                except Exception:
                    account_tz = timezone.utc
                sent_date = (
                    datetime.fromisoformat(now)
                    .astimezone(account_tz)
                    .date()
                    .isoformat()
                )
                cur = self._conn.execute(
                    """
                    UPDATE email_recipients SET status = 'sent', sent_at = ?,
                        sent_date = ?, claimed_at = NULL, error_code = '',
                        error_message = '', next_attempt_at = NULL, updated_at = ?
                    WHERE id = ? AND status = 'failed' AND error_code = 'unknown'
                    """,
                    (now, sent_date, now, int(recipient_id)),
                )
                if cur.rowcount != 1:
                    raise ValueError("收件人状态已变化，请刷新后重试")
            else:
                cur = self._conn.execute(
                    """
                    UPDATE email_recipients SET status = 'failed',
                        claimed_at = NULL, error_code = 'confirmed_not_delivered',
                        error_message = '人工确认未送达，已手动处理',
                        next_attempt_at = NULL, updated_at = ?
                    WHERE id = ? AND status = 'failed' AND error_code = 'unknown'
                    """,
                    (now, int(recipient_id)),
                )
                if cur.rowcount != 1:
                    raise ValueError("收件人状态已变化，请刷新后重试")
        self.sync_email_creator_state(
            str(row["creator_platform"]), str(row["creator_user_id"])
        )
        if delivered and bool(row["auto_mark_contacted"]):
            try:
                self.mark_contacted_from_email(
                    str(row["creator_platform"]),
                    str(row["creator_user_id"]),
                    note=f"人工确认已送达：{row['campaign_name'] or row['campaign_id']}",
                    actor_user_id=actor_user_id or row["campaign_created_by"],
                )
            except Exception:
                pass
        self.finish_email_campaign_if_done(int(row["campaign_id"]))
        return dict(row)

    def mark_contacted_from_email(
        self,
        platform: str,
        user_id: str,
        *,
        note: str,
        actor_user_id: int | None = None,
    ) -> bool:
        with self._conn:
            summary = self._cooperation_summary_row_locked(platform, user_id)
            if not summary or (
            str(summary["cooperation_status"] or "").strip() or "not_contacted"
        ) != "not_contacted":
                return False
            open_case = self._open_cooperation_case_locked(platform, user_id)
            if not open_case:
                return False
            try:
                self._update_cooperation_case_status_locked(
                    int(open_case["id"]),
                    "contacted",
                    note=note,
                    actor_user_id=actor_user_id,
                )
            except ValueError:
                return False
            self._sync_cooperation_summary_locked(platform, user_id)
        return True

    def mark_email_account_auth_failed(self, account_id: int, error: str) -> None:
        now = utc_now()
        with self._conn:
            self._conn.execute(
                "UPDATE email_accounts SET auth_failed_at = ?, auth_error = ?, "
                "updated_at = ? WHERE id = ?",
                (now, str(error or "")[:500], now, int(account_id)),
            )

    def clear_email_account_auth(self, account_id: int) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE email_accounts SET auth_failed_at = NULL, auth_error = '' "
                "WHERE id = ?",
                (int(account_id),),
            )
