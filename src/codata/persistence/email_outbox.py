# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403
from .common import _cooldown_until


class EmailOutboxMixin:

    def email_outbox(
        self,
        *,
        search: str = "",
        platform: str = "",
        round_id: int | None = None,
        owner: str = "all",
        status: str = "",
        page: int = 1,
        page_size: int = 50,
        cooldown_days: int = 30,
        creator_cooldown_days: int = 90,
    ) -> dict[str, Any]:
        valid_statuses = {
            "ready",
            "pending",
            "sending",
            "sent",
            "failed",
            "unknown",
            "skipped",
            "cooldown",
            "suppressed",
            "missing_email",
            "not_adopted",
        }
        status_filter = status if status in valid_statuses else ""
        now = datetime.now(timezone.utc)
        email_cutoff = datetime.fromtimestamp(
            now.timestamp() - max(0, int(cooldown_days)) * 86400,
            tz=timezone.utc,
        ).isoformat()
        creator_cutoff = datetime.fromtimestamp(
            now.timestamp() - max(0, int(creator_cooldown_days)) * 86400,
            tz=timezone.utc,
        ).isoformat()
        adopted_expr = (
            "EXISTS (SELECT 1 FROM creator_rounds cr "
            "WHERE cr.platform = c.platform AND cr.user_id = c.user_id "
            "AND cr.status = 'adopted')"
        )
        params: list[Any] = []
        conditions = []
        if round_id is not None:
            conditions.append(
                "EXISTS (SELECT 1 FROM creator_rounds cr "
                "WHERE cr.platform = c.platform AND cr.user_id = c.user_id "
                "AND cr.round_id = ?)"
            )
            params.append(int(round_id))
        conditions.extend(
            [
                platform_scope("c.platform"),
                f"({adopted_expr} OR e.email IS NOT NULL)",
                "(COALESCE(NULLIF(TRIM(c.cooperation_status), ''), 'not_contacted') "
                "= 'not_contacted' OR s.recipient_id IS NOT NULL)",
            ]
        )
        if platform:
            if is_visible_platform(platform):
                conditions.append("c.platform = ?")
                params.append(platform)
            else:
                conditions.append("1 = 0")
        query = search.strip()
        if query:
            like = f"%{query}%"
            conditions.append(
                "(c.nickname LIKE ? OR c.user_id LIKE ? OR COALESCE(e.email, '') LIKE ?)"
            )
            params.extend([like, like, like])
        owner_filter = str(owner or "all")
        if owner_filter == "unassigned":
            conditions.append("c.follow_up_user_id IS NULL")
        elif owner_filter not in {"", "all"}:
            conditions.append("c.follow_up_user_id = ?")
            params.append(int(owner_filter))
        where = " AND ".join(f"({item})" for item in conditions)
        cte = """
            WITH primary_emails AS (
                SELECT platform, user_id, email, email_normalized,
                       ROW_NUMBER() OVER (
                           PARTITION BY platform, user_id
                           ORDER BY is_primary DESC, id ASC
                       ) AS rn
                FROM creator_emails
            ),
            base AS (
                SELECT c.platform, c.user_id, c.nickname, c.avatar, c.fans,
                       c.profile_url, c.follow_up_user_id,
                       COALESCE(u.username, '') AS owner_username,
                       c.cooperation_status,
                       EXISTS (SELECT 1 FROM creator_rounds cr
                               WHERE cr.platform = c.platform
                                 AND cr.user_id = c.user_id
                                 AND cr.status = 'adopted') AS adopted_flag,
                       e.email, e.email_normalized,
                       (SELECT COUNT(*) FROM creator_emails ce
                        WHERE ce.platform = c.platform AND ce.user_id = c.user_id)
                           AS email_count,
                       s.recipient_id,
                       s.campaign_id,
                       s.status AS recipient_status,
                       s.error_code,
                       s.error_message,
                       s.attempts,
                       s.manual_retries,
                       s.sent_at AS recipient_sent_at,
                       s.next_attempt_at,
                       ec.status AS campaign_status,
                       ec.paused_reason,
                       ec.created_by AS campaign_created_by,
                       ec.name AS campaign_name,
                       ec.updated_at AS campaign_updated_at,
                       (SELECT MAX(r.sent_at) FROM email_recipients r
                        WHERE r.creator_platform = c.platform
                          AND r.creator_user_id = c.user_id
                          AND r.status = 'sent') AS last_creator_sent_at,
                       (SELECT MAX(r.sent_at) FROM email_recipients r
                        WHERE r.email_normalized = e.email_normalized
                          AND r.status = 'sent') AS last_email_sent_at,
                       EXISTS (SELECT 1 FROM email_suppressions s
                               WHERE s.email_normalized = e.email_normalized)
                           AS suppressed_flag
                FROM creators c
                LEFT JOIN users u ON u.id = c.follow_up_user_id
                LEFT JOIN primary_emails e
                    ON e.platform = c.platform AND e.user_id = c.user_id AND e.rn = 1
                LEFT JOIN email_creator_state s
                    ON s.platform = c.platform AND s.user_id = c.user_id
                LEFT JOIN email_campaigns ec ON ec.id = s.campaign_id
                WHERE {where}
            ),
            typed AS (
                SELECT base.*,
                       CASE
                           WHEN suppressed_flag = 1 THEN 'suppressed'
                           WHEN recipient_status = 'pending' THEN 'pending'
                           WHEN recipient_status = 'sending' THEN 'sending'
                           WHEN recipient_status = 'failed'
                             AND error_code = 'unknown' THEN 'unknown'
                           WHEN recipient_status = 'failed' THEN 'failed'
                           WHEN recipient_status = 'sent'
                             AND (last_creator_sent_at >= ?
                                  OR last_email_sent_at >= ?) THEN 'sent'
                           WHEN recipient_status = 'sent'
                             AND adopted_flag = 1
                             AND COALESCE(NULLIF(TRIM(cooperation_status), ''),
                                          'not_contacted') = 'not_contacted'
                             THEN 'ready'
                           WHEN recipient_status = 'sent' THEN 'sent'
                           WHEN email IS NULL THEN 'missing_email'
                           WHEN adopted_flag = 0 THEN 'not_adopted'
                           WHEN recipient_status = 'skipped'
                             AND COALESCE(error_code, '') <> 'cancelled'
                             AND suppressed_flag = 0
                             AND adopted_flag = 1
                             AND COALESCE(NULLIF(TRIM(cooperation_status), ''),
                                          'not_contacted') = 'not_contacted'
                             AND email IS NOT NULL
                             AND COALESCE(last_creator_sent_at, '') < ?
                             AND COALESCE(last_email_sent_at, '') < ?
                             THEN 'ready'
                           WHEN recipient_status = 'skipped'
                             AND error_code IN ('cooldown', 'creator_cooldown')
                             AND (last_creator_sent_at >= ?
                                  OR last_email_sent_at >= ?) THEN 'cooldown'
                           WHEN recipient_status = 'skipped' THEN 'skipped'
                           WHEN last_creator_sent_at >= ?
                             OR last_email_sent_at >= ? THEN 'cooldown'
                           ELSE 'ready'
                       END AS status
                FROM base
            )
        """.format(where=where)
        typed_params = [
            *params,
            creator_cutoff,
            email_cutoff,
            creator_cutoff,
            email_cutoff,
            creator_cutoff,
            email_cutoff,
            creator_cutoff,
            email_cutoff,
        ]
        self._conn.execute("DROP TABLE IF EXISTS temp.outbox_snapshot")
        self._conn.execute(
            "CREATE TEMP TABLE outbox_snapshot AS "
            + cte
            + " SELECT * FROM typed",
            typed_params,
        )
        counts = {
            name: 0
            for name in (
                "ready",
                "pending",
                "sending",
                "sent",
                "failed",
                "unknown",
                "skipped",
                "cooldown",
                "suppressed",
                "missing_email",
                "not_adopted",
            )
        }
        for row in self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM outbox_snapshot GROUP BY status"
        ).fetchall():
            counts[str(row["status"])] = int(row["n"] or 0)
        total = int(
            self._conn.execute(
                "SELECT COUNT(*) AS n FROM outbox_snapshot "
                "WHERE (? = '' OR status = ?)",
                (status_filter, status_filter),
            ).fetchone()["n"]
            or 0
        )
        page = max(1, int(page))
        page_size = max(1, min(200, int(page_size)))
        rows = self._conn.execute(
            """
            SELECT * FROM outbox_snapshot
            WHERE (? = '' OR status = ?)
            ORDER BY CASE status
                WHEN 'ready' THEN 0
                WHEN 'pending' THEN 1
                WHEN 'sending' THEN 2
                WHEN 'unknown' THEN 3
                WHEN 'failed' THEN 4
                WHEN 'missing_email' THEN 5
                WHEN 'not_adopted' THEN 6
                WHEN 'cooldown' THEN 7
                WHEN 'skipped' THEN 8
                WHEN 'sent' THEN 9
                ELSE 10 END,
                COALESCE(fans, 0) DESC, platform ASC, user_id ASC
            LIMIT ? OFFSET ?
            """,
            (status_filter, status_filter, page_size, (page - 1) * page_size),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            email_until = _cooldown_until(
                item.get("last_email_sent_at"), cooldown_days
            )
            creator_until = _cooldown_until(
                item.get("last_creator_sent_at"), creator_cooldown_days
            )
            until = max(
                [value for value in (email_until, creator_until) if value],
                default=None,
            )
            reason = ""
            if until and email_until == until:
                reason = "email"
            elif until and creator_until == until:
                reason = "creator"
            item["cooldown_until"] = (
                until.isoformat() if until and until > now else ""
            )
            item["cooldown_reason"] = reason if until and until > now else ""
            item["last_sent_at"] = max(
                [
                    value
                    for value in (
                        item.get("last_email_sent_at"),
                        item.get("last_creator_sent_at"),
                    )
                    if value
                ],
                default="",
            )
            items.append(item)
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "counts": counts,
        }

    def _sync_email_creator_state_locked(self, platform: str, user_id: str) -> None:
        row = self._conn.execute(
            """
            SELECT * FROM email_recipients
            WHERE creator_platform = ? AND creator_user_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (str(platform), str(user_id)),
        ).fetchone()
        if not row:
            self._conn.execute(
                "DELETE FROM email_creator_state WHERE platform = ? AND user_id = ?",
                (str(platform), str(user_id)),
            )
            return
        self._conn.execute(
            """
            INSERT INTO email_creator_state
            (platform, user_id, recipient_id, campaign_id, status, error_code,
             error_message, attempts, manual_retries, sent_at, sent_date,
             next_attempt_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, user_id) DO UPDATE SET
                recipient_id = excluded.recipient_id,
                campaign_id = excluded.campaign_id,
                status = excluded.status,
                error_code = excluded.error_code,
                error_message = excluded.error_message,
                attempts = excluded.attempts,
                manual_retries = excluded.manual_retries,
                sent_at = excluded.sent_at,
                sent_date = excluded.sent_date,
                next_attempt_at = excluded.next_attempt_at,
                updated_at = excluded.updated_at
            """,
            (
                str(platform),
                str(user_id),
                int(row["id"]),
                int(row["campaign_id"]),
                str(row["status"]),
                str(row["error_code"] or ""),
                str(row["error_message"] or ""),
                int(row["attempts"] or 0),
                int(row["manual_retries"] or 0),
                row["sent_at"],
                row["sent_date"],
                row["next_attempt_at"],
                row["updated_at"] or utc_now(),
            ),
        )

    def sync_email_creator_state(self, platform: str, user_id: str) -> None:
        with self._conn:
            self._sync_email_creator_state_locked(platform, user_id)

    def sync_email_creator_state_by_recipient(self, recipient_id: int) -> None:
        row = self._conn.execute(
            "SELECT creator_platform, creator_user_id FROM email_recipients WHERE id = ?",
            (int(recipient_id),),
        ).fetchone()
        if row:
            self.sync_email_creator_state(
                str(row["creator_platform"]), str(row["creator_user_id"])
            )

    def email_recipient(self, recipient_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT r.*, c.created_by, c.status AS campaign_status
            FROM email_recipients r
            JOIN email_campaigns c ON c.id = r.campaign_id
            WHERE r.id = ?
            """,
            (int(recipient_id),),
        ).fetchone()
        return dict(row) if row else None

    def retry_email_recipient(
        self, recipient_id: int, *, confirm_unknown: bool = False
    ) -> int:
        now = utc_now()
        with self.transaction():
            row = self._conn.execute(
                """
                SELECT r.*, c.status AS campaign_status
                FROM email_recipients r
                JOIN email_campaigns c ON c.id = r.campaign_id
                WHERE r.id = ?
                """,
                (int(recipient_id),),
            ).fetchone()
            if not row:
                raise ValueError("收件人不存在")
            if str(row["status"]) != "failed":
                raise ValueError("只有失败的邮件可以重试")
            if str(row["error_code"] or "") == "unknown" and not confirm_unknown:
                raise ValueError("发送结果未知，请先人工核实是否已送达；确认仍要重试后再操作")
            if int(row["manual_retries"] or 0) >= 3:
                raise ValueError("已达到人工重试上限")
            if str(row["campaign_status"]) == "cancelled":
                raise ValueError("已取消的任务不能重试")
            cur = self._conn.execute(
                "UPDATE email_recipients SET status = 'pending', attempts = 0, "
                "manual_retries = manual_retries + 1, claimed_at = NULL, "
                "next_attempt_at = NULL, error_code = '', error_message = '', "
                "updated_at = ? WHERE id = ? AND status = 'failed' "
                "AND manual_retries = ? AND error_code = ?",
                (
                    now,
                    int(recipient_id),
                    int(row["manual_retries"] or 0),
                    str(row["error_code"] or ""),
                ),
            )
            if cur.rowcount != 1:
                raise ValueError("收件人状态已变化，请刷新后重试")
            self._conn.execute(
                "UPDATE email_campaigns SET status = 'scheduled', "
                "finished_at = NULL, updated_at = ? WHERE id = ? AND status = 'completed'",
                (now, int(row["campaign_id"])),
            )
        self.sync_email_creator_state(
            str(row["creator_platform"]), str(row["creator_user_id"])
        )
        return int(row["campaign_id"])

    def cancel_email_recipient(self, recipient_id: int) -> int:
        now = utc_now()
        with self.transaction():
            row = self._conn.execute(
                "SELECT * FROM email_recipients WHERE id = ?",
                (int(recipient_id),),
            ).fetchone()
            if not row:
                raise ValueError("收件人不存在")
            if str(row["status"]) != "pending":
                raise ValueError("只有待发送的邮件可以取消")
            cur = self._conn.execute(
                "UPDATE email_recipients SET status = 'skipped', claimed_at = NULL, "
                "error_code = 'cancelled', error_message = '手动取消', "
                "next_attempt_at = NULL, updated_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (now, int(recipient_id)),
            )
            if cur.rowcount != 1:
                raise ValueError("收件人状态已变化，请刷新后重试")
        self.sync_email_creator_state(
            str(row["creator_platform"]), str(row["creator_user_id"])
        )
        self.finish_email_campaign_if_done(int(row["campaign_id"]))
        return int(row["campaign_id"])

    def acquire_email_worker(
        self, owner: str, *, stale_seconds: int = 60, now: str | None = None
    ) -> bool:
        stamp = now or utc_now()
        cutoff = (
            datetime.fromisoformat(stamp) - timedelta(seconds=max(5, stale_seconds))
        ).isoformat()
        with self.transaction():
            row = self._conn.execute(
                "SELECT owner, heartbeat_at FROM email_worker_state WHERE id = 1"
            ).fetchone()
            if (
                row
                and row["owner"]
                and row["owner"] != owner
                and str(row["heartbeat_at"] or "") > cutoff
            ):
                return False
            self._conn.execute(
                "INSERT INTO email_worker_state (id, owner, heartbeat_at) "
                "VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "owner = excluded.owner, heartbeat_at = excluded.heartbeat_at",
                (owner, stamp),
            )
        return True

    def renew_email_worker(self, owner: str, *, now: str | None = None) -> bool:
        stamp = now or utc_now()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE email_worker_state SET heartbeat_at = ? "
                "WHERE id = 1 AND owner = ?",
                (stamp, owner),
            )
        return cur.rowcount > 0

    def record_email_worker_tick(self, owner: str, error: str = "") -> None:
        now = utc_now()
        with self._conn:
            self._conn.execute(
                "UPDATE email_worker_state SET heartbeat_at = ?, last_tick_at = ?, "
                "last_error = ? WHERE id = 1 AND owner = ?",
                (now, now, str(error or "")[:500], owner),
            )

    def email_worker_status(self) -> dict[str, Any]:
        state = self._conn.execute(
            "SELECT * FROM email_worker_state WHERE id = 1"
        ).fetchone()
        counts = self._conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM email_campaigns
                 WHERE status IN ('scheduled', 'sending')) AS active_campaigns,
                (SELECT COUNT(*) FROM email_recipients r
                 JOIN email_campaigns c ON c.id = r.campaign_id
                 WHERE r.status = 'pending'
                   AND c.status IN ('scheduled', 'sending')) AS pending_recipients,
                (SELECT COUNT(*) FROM email_recipients
                 WHERE status = 'sending') AS sending_recipients,
                (SELECT COUNT(*) FROM email_recipients r
                 JOIN email_campaigns c ON c.id = r.campaign_id
                 WHERE r.status = 'failed'
                   AND c.status IN ('scheduled', 'sending')) AS failed_recipients
            """
        ).fetchone()
        result = dict(state) if state else {}
        result.update(dict(counts) if counts else {})
        return result

    def create_email_unsubscribe_token(
        self,
        *,
        email: str,
        creator_platform: str,
        creator_user_id: str,
        campaign_id: int,
        recipient_id: int,
        expires_days: int = 90,
    ) -> str:
        raw = secrets.token_urlsafe(32)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        expires = datetime.fromtimestamp(
            now.timestamp() + max(1, int(expires_days)) * 86400,
            tz=timezone.utc,
        )
        normalized = normalize_email_address(email)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO email_unsubscribe_tokens
                (token_hash, email, email_normalized, creator_platform,
                 creator_user_id, campaign_id, recipient_id, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    digest,
                    str(email).strip(),
                    normalized,
                    creator_platform,
                    creator_user_id,
                    int(campaign_id),
                    int(recipient_id),
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )
        return raw

    def get_email_unsubscribe_token(self, raw_token: str) -> dict[str, Any] | None:
        digest = hashlib.sha256(str(raw_token or "").encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        row = self._conn.execute(
            "SELECT * FROM email_unsubscribe_tokens WHERE token_hash = ?",
            (digest,),
        ).fetchone()
        if not row:
            return None
        try:
            expires = datetime.fromisoformat(str(row["expires_at"]))
        except ValueError:
            return None
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires < now:
            return None
        item = dict(row)
        item["already_used"] = bool(item.get("used_at"))
        item.pop("token_hash", None)
        return item

    def apply_email_unsubscribe(self, raw_token: str) -> dict[str, Any] | None:
        digest = hashlib.sha256(str(raw_token or "").encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM email_unsubscribe_tokens WHERE token_hash = ?",
                (digest,),
            ).fetchone()
            if not row:
                return None
            try:
                expires = datetime.fromisoformat(str(row["expires_at"]))
            except ValueError:
                return None
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires < now:
                return None
            normalized = str(row["email_normalized"])
            self._conn.execute(
                """
                INSERT INTO email_suppressions
                (email, email_normalized, reason, source, created_by, created_at)
                VALUES (?, ?, '用户退订', 'link', NULL, ?)
                ON CONFLICT(email_normalized) DO UPDATE SET
                    reason = excluded.reason, source = excluded.source
                """,
                (row["email"], normalized, now.isoformat()),
            )
            self._conn.execute(
                "UPDATE email_unsubscribe_tokens SET used_at = COALESCE(used_at, ?) "
                "WHERE id = ?",
                (now.isoformat(), int(row["id"])),
            )
            affected = self._conn.execute(
                "SELECT DISTINCT campaign_id FROM email_recipients "
                "WHERE email_normalized = ? AND status = 'pending'",
                (normalized,),
            ).fetchall()
            affected_creators = self._conn.execute(
                "SELECT DISTINCT creator_platform, creator_user_id FROM email_recipients "
                "WHERE email_normalized = ? AND status = 'pending'",
                (normalized,),
            ).fetchall()
            skipped_cur = self._conn.execute(
                "UPDATE email_recipients SET status = 'skipped', claimed_at = NULL, "
                "error_code = 'unsubscribed', error_message = '用户通过邮件退订', "
                "next_attempt_at = NULL, updated_at = ? "
                "WHERE email_normalized = ? AND status = 'pending'",
                (now.isoformat(), normalized),
            )
            skipped_count = max(0, skipped_cur.rowcount)
        for item in affected:
            if item["campaign_id"] is not None:
                self.finish_email_campaign_if_done(int(item["campaign_id"]))
        for item in affected_creators:
            self.sync_email_creator_state(
                str(item["creator_platform"]), str(item["creator_user_id"])
            )
        return {
            "email": row["email"],
            "already_used": bool(row["used_at"]),
            "skipped_recipients": skipped_count,
        }
