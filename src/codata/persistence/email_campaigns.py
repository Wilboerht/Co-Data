# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class EmailCampaignsMixin:
    def create_email_campaign(
        self,
        *,
        name: str,
        account_id: int,
        subject: str,
        body: str,
        timezone: str,
        window_start: str,
        window_end: str,
        weekdays: str,
        interval_seconds: int,
        jitter_seconds: int,
        daily_limit: int,
        auto_mark_contacted: bool,
        recipients: list[dict[str, Any]],
        created_by: int | None,
        scheduled_start: str | None = None,
        schedule: bool = False,
        policy_mode: str = "campaign",
    ) -> dict[str, Any]:
        now = utc_now()
        policy_mode = "account" if policy_mode == "account" else "campaign"
        inserted = 0
        skipped: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        seen_emails: set[str] = set()
        with self.transaction():
            account = self._conn.execute(
                "SELECT * FROM email_accounts WHERE id = ?", (int(account_id),)
            ).fetchone()
            if not account:
                raise ValueError("发件账号不存在")
            if schedule and not bool(account["enabled"]):
                raise ValueError("发件账号已停用")
            cur = self._conn.execute(
                """
                INSERT INTO email_campaigns
                (name, account_id, subject, body, status, timezone,
                 window_start, window_end, weekdays, interval_seconds,
                 jitter_seconds, daily_limit, auto_mark_contacted,
                 created_by, created_at, updated_at, policy_mode)
                VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(name or "").strip()[:80],
                    int(account_id),
                    str(subject or "").strip()[:200],
                    str(body or ""),
                    str(timezone or "Asia/Shanghai")[:64],
                    str(window_start or "09:00"),
                    str(window_end or "18:00"),
                    str(weekdays or "[1,2,3,4,5]"),
                    max(1, min(3600, int(interval_seconds or 60))),
                    max(0, min(600, int(jitter_seconds or 0))),
                    max(0, min(500, int(daily_limit if daily_limit is not None else 20))),
                    1 if auto_mark_contacted else 0,
                    created_by,
                    now,
                    now,
                    policy_mode,
                ),
            )
            campaign_id = int(cur.lastrowid)
            for recipient in recipients:
                platform = str(recipient.get("platform") or "").strip()
                creator_user_id = str(recipient.get("user_id") or "").strip()
                if not platform or not creator_user_id:
                    skipped.append({"user_id": creator_user_id, "reason": "缺少达人标识"})
                    continue
                try:
                    email_value = normalize_email_address(recipient.get("email"))
                except ValueError:
                    skipped.append({"user_id": creator_user_id, "reason": "邮箱格式不正确"})
                    continue
                key = (platform, creator_user_id)
                if key in seen or email_value in seen_emails:
                    skipped.append({"user_id": creator_user_id, "reason": "重复收件人"})
                    continue
                seen.add(key)
                seen_emails.add(email_value)
                creator = self._conn.execute(
                    "SELECT cooperation_status, nickname FROM creators "
                    "WHERE platform = ? AND user_id = ?",
                    (platform, creator_user_id),
                ).fetchone()
                if not creator:
                    skipped.append({"user_id": creator_user_id, "reason": "达人不存在"})
                    continue
                if (
                    str(creator["cooperation_status"] or "").strip()
                    or "not_contacted"
                ) != "not_contacted":
                    skipped.append({"user_id": creator_user_id, "reason": "合作状态不是未联系"})
                    continue
                adopted = self._conn.execute(
                    "SELECT 1 FROM creator_rounds WHERE platform = ? AND user_id = ? "
                    "AND status = 'adopted' LIMIT 1",
                    (platform, creator_user_id),
                ).fetchone()
                if not adopted:
                    skipped.append({"user_id": creator_user_id, "reason": "达人未采用"})
                    continue
                active = self._conn.execute(
                    """
                    SELECT c.id FROM email_recipients r
                    JOIN email_campaigns c ON c.id = r.campaign_id
                    WHERE r.creator_platform = ? AND r.creator_user_id = ?
                      AND r.status IN ('pending', 'sending')
                      AND c.status IN ('draft', 'scheduled', 'sending', 'paused')
                    LIMIT 1
                    """,
                    (platform, creator_user_id),
                ).fetchone()
                if active:
                    skipped.append(
                        {
                            "user_id": creator_user_id,
                            "reason": f"已在未结束的发件任务 #{active['id']} 中",
                        }
                    )
                    continue
                unknown = self._conn.execute(
                    """
                    SELECT 1 FROM email_recipients r
                    WHERE r.creator_platform = ? AND r.creator_user_id = ?
                      AND r.status = 'failed' AND r.error_code = 'unknown'
                    LIMIT 1
                    """,
                    (platform, creator_user_id),
                ).fetchone()
                if unknown:
                    skipped.append(
                        {
                            "user_id": creator_user_id,
                            "reason": "该达人有发送结果未知的邮件，请先人工确认是否已送达",
                        }
                    )
                    continue
                suppressed = self._conn.execute(
                    "SELECT 1 FROM email_suppressions WHERE email_normalized = ?",
                    (email_value,),
                ).fetchone()
                if suppressed:
                    skipped.append({"user_id": creator_user_id, "reason": "邮箱在退订名单"})
                    continue
                self._add_creator_email_locked(
                    platform,
                    creator_user_id,
                    email_value,
                    source="campaign",
                    created_by=created_by,
                )
                self._conn.execute(
                    """
                    INSERT INTO email_recipients
                    (campaign_id, creator_platform, creator_user_id, creator_nickname,
                     email, email_normalized, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        campaign_id,
                        platform,
                        creator_user_id,
                        str(recipient.get("nickname") or creator["nickname"] or ""),
                        email_value,
                        email_value,
                        now,
                        now,
                    ),
                )
                self._sync_email_creator_state_locked(platform, creator_user_id)
                inserted += 1
            for item in skipped:
                recipient = next(
                    (
                        candidate
                        for candidate in recipients
                        if str(candidate.get("user_id") or "") == item["user_id"]
                    ),
                    {},
                )
                email_value = str(recipient.get("email") or "").strip().lower()
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO email_campaign_skips
                    (campaign_id, creator_platform, creator_user_id, email_normalized,
                     reason, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        campaign_id,
                        str(recipient.get("platform") or ""),
                        item["user_id"],
                        email_value,
                        item["reason"],
                        now,
                    ),
                )
            if inserted == 0:
                raise ValueError("没有可发送的有效收件人，未创建发件任务")
            if schedule:
                self._conn.execute(
                    """
                    UPDATE email_campaigns SET status = 'scheduled', scheduled_start = ?,
                        updated_at = ? WHERE id = ?
                    """,
                    (scheduled_start, now, campaign_id),
                )
        return {
            "campaign_id": campaign_id,
            "inserted": inserted,
            "skipped": skipped,
        }

    def update_email_campaign(self, campaign_id: int, **fields: Any) -> None:
        allowed = {
            "name",
            "account_id",
            "subject",
            "body",
            "timezone",
            "window_start",
            "window_end",
            "weekdays",
            "interval_seconds",
            "jitter_seconds",
            "daily_limit",
            "auto_mark_contacted",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return
        now = utc_now()
        with self._conn:
            row = self._conn.execute(
                "SELECT status FROM email_campaigns WHERE id = ?", (int(campaign_id),)
            ).fetchone()
            if not row:
                raise ValueError("发件任务不存在")
            if row["status"] != "draft":
                raise ValueError("只有草稿状态可以编辑")
            updates["updated_at"] = now
            sets = ", ".join(f"{key} = ?" for key in updates)
            self._conn.execute(
                f"UPDATE email_campaigns SET {sets} WHERE id = ?",
                [*updates.values(), int(campaign_id)],
            )

    def schedule_email_campaign(
        self,
        campaign_id: int,
        *,
        scheduled_start: str | None,
        timezone: str,
        window_start: str,
        window_end: str,
        weekdays: str,
        interval_seconds: int,
        jitter_seconds: int,
        daily_limit: int,
    ) -> None:
        now = utc_now()
        with self.transaction():
            row = self._conn.execute(
                """
                SELECT c.status, a.enabled, a.auth_error
                FROM email_campaigns c
                JOIN email_accounts a ON a.id = c.account_id
                WHERE c.id = ?
                """,
                (int(campaign_id),),
            ).fetchone()
            if not row:
                raise ValueError("发件任务或发件账号不存在")
            if row["status"] != "draft":
                raise ValueError("只有草稿状态可以计划发送")
            if not bool(row["enabled"]):
                raise ValueError("发件账号已停用")
            if str(row["auth_error"] or "").strip():
                raise ValueError("发件账号认证失败，请先更新密码并测试")
            recipients = self._conn.execute(
                "SELECT COUNT(*) AS n FROM email_recipients "
                "WHERE campaign_id = ? AND status = 'pending'",
                (int(campaign_id),),
            ).fetchone()
            if int(recipients["n"] or 0) == 0:
                raise ValueError("发件任务没有待发送收件人")
            self._conn.execute(
                """
                UPDATE email_campaigns SET status = 'scheduled',
                    scheduled_start = ?, timezone = ?, window_start = ?,
                    window_end = ?, weekdays = ?, interval_seconds = ?,
                    jitter_seconds = ?, daily_limit = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    scheduled_start,
                    str(timezone or "Asia/Shanghai")[:64],
                    str(window_start or "09:00"),
                    str(window_end or "18:00"),
                    str(weekdays or "[1,2,3,4,5]"),
                    max(1, min(3600, int(interval_seconds or 60))),
                    max(0, min(600, int(jitter_seconds or 0))),
                    max(0, min(500, int(daily_limit if daily_limit is not None else 20))),
                    now,
                    int(campaign_id),
                ),
            )

    def cancel_email_campaign(self, campaign_id: int, reason: str = "") -> None:
        now = utc_now()
        affected_creators = self._conn.execute(
            "SELECT DISTINCT creator_platform, creator_user_id FROM email_recipients "
            "WHERE campaign_id = ?",
            (int(campaign_id),),
        ).fetchall()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE email_campaigns SET status = 'cancelled', finished_at = ?, "
                "paused_reason = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('draft', 'scheduled', 'sending', 'paused')",
                (now, str(reason or "")[:200], now, int(campaign_id)),
            )
            if cur.rowcount:
                self._conn.execute(
                    "UPDATE email_recipients SET status = 'skipped', claimed_at = NULL, "
                    "error_code = 'cancelled', error_message = '已随发件活动取消', "
                    "next_attempt_at = NULL, updated_at = ? "
                    "WHERE campaign_id = ? AND status = 'pending'",
                    (now, int(campaign_id)),
                )
        if cur.rowcount == 0:
            raise ValueError("当前状态不可取消")
        for item in affected_creators:
            self.sync_email_creator_state(
                str(item["creator_platform"]), str(item["creator_user_id"])
            )

    def delete_email_campaign(self, campaign_id: int) -> None:
        affected_creators = self._conn.execute(
            "SELECT DISTINCT creator_platform, creator_user_id FROM email_recipients "
            "WHERE campaign_id = ?",
            (int(campaign_id),),
        ).fetchall()
        with self._conn:
            row = self._conn.execute(
                "SELECT status FROM email_campaigns WHERE id = ?", (int(campaign_id),)
            ).fetchone()
            if not row:
                raise ValueError("发件任务不存在")
            if row["status"] != "draft":
                raise ValueError("只有草稿任务可以删除；已计划/已发送任务请取消或归档记录")
            self._conn.execute(
                "DELETE FROM email_recipients WHERE campaign_id = ?", (int(campaign_id),)
            )
            self._conn.execute(
                "DELETE FROM email_campaigns WHERE id = ?", (int(campaign_id),)
            )
        for item in affected_creators:
            self.sync_email_creator_state(
                str(item["creator_platform"]), str(item["creator_user_id"])
            )

    def list_email_campaigns(
        self, user_id: int, *, is_admin: bool = False
    ) -> list[dict[str, Any]]:
        where = "" if is_admin else "WHERE c.created_by = ?"
        params: tuple[Any, ...] = () if is_admin else (int(user_id),)
        rows = self._conn.execute(
            f"""
            SELECT c.*, a.label AS account_label, a.from_email AS account_from_email,
                   a.scope AS account_scope,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id) AS recipients,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id AND r.status = 'sent') AS sent,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id AND r.status = 'failed') AS failed,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id AND r.status = 'skipped') AS skipped
            FROM email_campaigns c
            LEFT JOIN email_accounts a ON a.id = c.account_id
            {where}
            ORDER BY c.id DESC
            """,
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def email_campaign_detail(self, campaign_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT c.*, a.label AS account_label, a.from_email AS account_from_email,
                   a.scope AS account_scope, a.enabled AS account_enabled,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id) AS recipients,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id AND r.status = 'sent') AS sent,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id AND r.status = 'failed') AS failed,
                   (SELECT COUNT(*) FROM email_recipients r
                    WHERE r.campaign_id = c.id AND r.status = 'skipped') AS skipped
            FROM email_campaigns c
            LEFT JOIN email_accounts a ON a.id = c.account_id
            WHERE c.id = ?
            """,
            (int(campaign_id),),
        ).fetchone()
        return dict(row) if row else None

    def email_campaign_recipients(
        self,
        campaign_id: int,
        *,
        status: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        conditions = ["campaign_id = ?"]
        params: list[Any] = [int(campaign_id)]
        if status:
            conditions.append("status = ?")
            params.append(status)
        where = " AND ".join(conditions)
        total = int(
            self._conn.execute(
                f"SELECT COUNT(*) AS n FROM email_recipients WHERE {where}",
                params,
            ).fetchone()["n"]
            or 0
        )
        page = max(1, int(page))
        page_size = max(1, min(200, int(page_size)))
        rows = self._conn.execute(
            f"SELECT * FROM email_recipients WHERE {where} "
            "ORDER BY id ASC LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def email_campaign_skips(self, campaign_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM email_campaign_skips WHERE campaign_id = ? ORDER BY id",
            (int(campaign_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def pause_email_campaign(self, campaign_id: int, reason: str) -> int:
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE email_campaigns SET status = 'paused', paused_reason = ?, "
                "updated_at = ? WHERE id = ? AND status IN ('scheduled', 'sending')",
                (str(reason or "")[:200], now, int(campaign_id)),
            )
        return max(0, cur.rowcount)

    def resume_email_campaign(self, campaign_id: int) -> int:
        now = utc_now()
        with self._conn:
            campaign = self._conn.execute(
                """
                SELECT a.enabled, a.auth_error FROM email_campaigns c
                JOIN email_accounts a ON a.id = c.account_id
                WHERE c.id = ? AND c.status = 'paused'
                """,
                (int(campaign_id),),
            ).fetchone()
            if not campaign:
                return 0
            if not bool(campaign["enabled"]):
                raise ValueError("发件账号已停用，请先启用后再恢复")
            if str(campaign["auth_error"] or "").strip():
                raise ValueError("发件账号认证失败，请先更新密码并测试")
            cur = self._conn.execute(
                "UPDATE email_campaigns SET status = 'scheduled', paused_reason = '', "
                "updated_at = ? WHERE id = ? AND status = 'paused'",
                (now, int(campaign_id)),
            )
        return max(0, cur.rowcount)

    def retry_failed_email_recipients(
        self, campaign_id: int, *, confirm_unknown: bool = False
    ) -> int:
        now = utc_now()
        with self._conn:
            campaign = self._conn.execute(
                "SELECT status FROM email_campaigns WHERE id = ?",
                (int(campaign_id),),
            ).fetchone()
            if not campaign:
                raise ValueError("发件任务不存在")
            if str(campaign["status"]) == "cancelled":
                raise ValueError("已取消的任务不能重试，请新建任务")
            if not confirm_unknown:
                unknown = self._conn.execute(
                    "SELECT 1 FROM email_recipients "
                    "WHERE campaign_id = ? AND status = 'failed' AND error_code = 'unknown' "
                    "AND manual_retries < 3 LIMIT 1",
                    (int(campaign_id),),
                ).fetchone()
                if unknown:
                    raise ValueError("包含发送结果未知的邮件，请先人工核实并明确确认重试")
            cur = self._conn.execute(
                """
                UPDATE email_recipients SET status = 'pending', attempts = 0,
                    manual_retries = manual_retries + 1,
                    next_attempt_at = NULL, error_code = '', error_message = '',
                    updated_at = ?
                WHERE campaign_id = ? AND status = 'failed' AND manual_retries < 3
                """,
                (now, int(campaign_id)),
            )
            changed = max(0, cur.rowcount)
            if changed:
                self._conn.execute(
                    "UPDATE email_campaigns SET status = 'scheduled', "
                    "finished_at = NULL, updated_at = ? "
                    "WHERE id = ? AND status = 'completed'",
                    (now, int(campaign_id)),
                )
        return changed

    def finish_email_campaign_if_done(self, campaign_id: int) -> bool:
        now = utc_now()
        with self._conn:
            remaining = self._conn.execute(
                "SELECT COUNT(*) AS n FROM email_recipients "
                "WHERE campaign_id = ? AND status IN ('pending', 'sending')",
                (int(campaign_id),),
            ).fetchone()
            if int(remaining["n"] or 0) > 0:
                return False
            cur = self._conn.execute(
                "UPDATE email_campaigns SET status = 'completed', finished_at = ?, "
                "updated_at = ? WHERE id = ? "
                "AND status IN ('sending', 'scheduled', 'paused')",
                (now, now, int(campaign_id)),
            )
        return cur.rowcount > 0

    def resume_paused_campaigns_for_account(self, account_id: int) -> int:
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE email_campaigns SET status = 'scheduled', paused_reason = '', "
                "updated_at = ? WHERE account_id = ? AND status = 'paused' "
                "AND paused_reason LIKE '发件账号认证失败%' "
                "AND EXISTS (SELECT 1 FROM email_accounts a "
                "WHERE a.id = account_id AND a.enabled = 1 AND TRIM(a.auth_error) = '')",
                (now, int(account_id)),
            )
        return max(0, cur.rowcount)
