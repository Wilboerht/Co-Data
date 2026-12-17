from __future__ import annotations

import json
import logging
import random
import time
import uuid
from datetime import datetime, timezone
from email.utils import make_msgid
from logging.handlers import RotatingFileHandler
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .config import Settings, valid_public_url
from .db import Database, utc_now
from .email_crypto import EmailKeyError, decrypt_secret, key_fingerprint
from .email_sender import EmailSendError, get_smtp_credential, send_plain_email
from .email_signature import compose_email_bodies
from .email_templates import creator_context, render_template, sender_context
from .platform_scope import platform_scope

TICK_SECONDS = 5
WORKER_STALE_SECONDS = 120
MAX_ATTEMPTS = 3
STUCK_MINUTES = 10
RETRY_BACKOFF_SECONDS = (60, 300, 900)
RECIPIENT_TERMINAL = {"sent", "failed", "skipped"}

logger = logging.getLogger("codata.email")


def _parse_time(value: str, default: str) -> tuple[int, int]:
    text = str(value or default)
    try:
        hour, minute = text.split(":", 1)
        return int(hour), int(minute)
    except (TypeError, ValueError):
        hour, minute = default.split(":", 1)
        return int(hour), int(minute)


def _campaign_timezone(campaign: dict[str, Any]) -> ZoneInfo | None:
    try:
        return ZoneInfo(str(campaign.get("timezone") or "Asia/Shanghai"))
    except Exception:
        return None


def _account_timezone(campaign: dict[str, Any]) -> ZoneInfo | None:
    try:
        return ZoneInfo(
            str(
                campaign.get("account_timezone")
                or campaign.get("timezone")
                or "Asia/Shanghai"
            )
        )
    except Exception:
        return None


def _scheduled_at(campaign: dict[str, Any], tz: ZoneInfo) -> datetime | None:
    raw = str(campaign.get("scheduled_start") or "").strip()
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    return value.astimezone(timezone.utc)


def _within_window(campaign: dict[str, Any], tz: ZoneInfo, now: datetime) -> bool:
    try:
        weekdays = {
            int(item) for item in json.loads(campaign.get("weekdays") or "[]")
        }
    except (TypeError, ValueError):
        weekdays = {1, 2, 3, 4, 5}
    local_now = now.astimezone(tz)
    if weekdays and local_now.isoweekday() not in weekdays:
        return False
    start_hour, start_minute = _parse_time(str(campaign.get("window_start")), "09:00")
    end_hour, end_minute = _parse_time(str(campaign.get("window_end")), "18:00")
    current = local_now.hour * 60 + local_now.minute
    return start_hour * 60 + start_minute <= current < end_hour * 60 + end_minute


def _count_sent_today(db: Database, campaign_id: int, today: str) -> int:
    row = db._conn.execute(
        "SELECT COUNT(*) AS n FROM email_recipients "
        "WHERE campaign_id = ? AND status = 'sent' AND sent_date = ?",
        (int(campaign_id), today),
    ).fetchone()
    return int(row["n"] or 0)


def _count_account_sent_today(db: Database, account_id: int, day: str) -> int:
    row = db._conn.execute(
        """
        SELECT COUNT(*) AS n
        FROM email_recipients r
        JOIN email_campaigns c ON c.id = r.campaign_id
        WHERE c.account_id = ? AND r.status = 'sent'
          AND r.sent_date = ?
        """,
        (int(account_id), day),
    ).fetchone()
    return int(row["n"] or 0)


def _recently_emailed_creator(
    db: Database,
    platform: str,
    user_id: str,
    *,
    days: int,
    exclude_campaign_id: int,
    now: datetime,
) -> bool:
    if days <= 0:
        return False
    cutoff = datetime.fromtimestamp(
        now.timestamp() - days * 86400, tz=timezone.utc
    ).isoformat()
    row = db._conn.execute(
        """
        SELECT 1 FROM email_recipients r
        WHERE r.creator_platform = ? AND r.creator_user_id = ?
          AND (r.status = 'sent'
               OR (r.status = 'failed' AND r.error_code = 'unknown'))
          AND COALESCE(r.sent_at, r.last_attempt_at) IS NOT NULL
          AND COALESCE(r.sent_at, r.last_attempt_at) >= ?
          AND r.campaign_id <> ?
        LIMIT 1
        """,
        (platform, user_id, cutoff, int(exclude_campaign_id)),
    ).fetchone()
    return bool(row)


def _last_attempt_at(
    db: Database, *, campaign_id: int | None, account_id: int | None
) -> datetime | None:
    if campaign_id is not None:
        row = db._conn.execute(
            "SELECT MAX(COALESCE(last_attempt_at, sent_at)) AS last "
            "FROM email_recipients WHERE campaign_id = ?",
            (int(campaign_id),),
        ).fetchone()
    else:
        row = db._conn.execute(
            """
            SELECT MAX(COALESCE(r.last_attempt_at, r.sent_at)) AS last
            FROM email_recipients r
            JOIN email_campaigns c ON c.id = r.campaign_id
            WHERE c.account_id = ?
            """,
            (int(account_id or 0),),
        ).fetchone()
    raw = str((row["last"] if row else "") or "")
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _campaign_ready(
    db: Database, campaign: dict[str, Any], now: datetime
) -> tuple[bool, str]:
    tz = _campaign_timezone(campaign)
    if tz is None:
        return False, "时区无效"
    scheduled = _scheduled_at(campaign, tz)
    if scheduled is not None and scheduled > now:
        return False, "尚未到计划开始时间"
    if not _within_window(campaign, tz, now):
        return False, "不在发送时段"
    account_tz = _account_timezone(campaign) or tz
    local_today = now.astimezone(account_tz).date().isoformat()
    raw_daily_limit = campaign.get("daily_limit")
    daily_limit = 20 if raw_daily_limit is None else max(0, int(raw_daily_limit))
    if (
        daily_limit > 0
        and _count_sent_today(db, int(campaign["id"]), local_today) >= daily_limit
    ):
        return False, "已达到任务每日上限"
    raw_account_limit = campaign.get("account_daily_limit")
    account_limit = (
        20 if raw_account_limit is None else max(0, int(raw_account_limit))
    )
    if account_limit > 0 and (
        _count_account_sent_today(db, int(campaign["account_id"]), local_today)
        >= account_limit
    ):
        return False, "已达到账号每日上限"
    interval = max(1, int(campaign.get("interval_seconds") or 60))
    jitter = max(0, int(campaign.get("jitter_seconds") or 0))
    last_campaign = _last_attempt_at(
        db, campaign_id=int(campaign["id"]), account_id=None
    )
    if last_campaign is not None and (now - last_campaign).total_seconds() < interval:
        return False, "任务发送间隔未到"
    account_interval = max(
        interval, int(campaign.get("account_min_interval") or 60)
    )
    last_account = _last_attempt_at(
        db, campaign_id=None, account_id=int(campaign["account_id"])
    )
    if last_account is not None and (
        now - last_account
    ).total_seconds() < account_interval + random.randint(0, jitter):
        return False, "账号发送间隔未到"
    return True, ""


def _recently_emailed(
    db: Database,
    email: str,
    *,
    days: int,
    exclude_campaign_id: int,
    now: datetime,
) -> bool:
    if days <= 0:
        return False
    cutoff = datetime.fromtimestamp(
        now.timestamp() - days * 86400, tz=timezone.utc
    ).isoformat()
    row = db._conn.execute(
        """
        SELECT 1
        FROM email_recipients r
        WHERE r.email_normalized = ?
          AND (r.status = 'sent'
               OR (r.status = 'failed' AND r.error_code = 'unknown'))
          AND COALESCE(r.sent_at, r.last_attempt_at) IS NOT NULL
          AND COALESCE(r.sent_at, r.last_attempt_at) >= ?
          AND r.campaign_id <> ?
        LIMIT 1
        """,
        (str(email or "").strip().lower(), cutoff, int(exclude_campaign_id)),
    ).fetchone()
    return bool(row)


def _is_suppressed(db: Database, email: str) -> bool:
    row = db._conn.execute(
        "SELECT 1 FROM email_suppressions WHERE email_normalized = ? LIMIT 1",
        (str(email or "").strip().lower(),),
    ).fetchone()
    return bool(row)


def _release_recipient(db: Database, recipient_id: int, *, error: str = "") -> None:
    _update_recipient(
        db,
        int(recipient_id),
        status="pending",
        claimed_at=None,
        error_code="paused" if not error else "released",
        error_message=error[:500],
        next_attempt_at=None,
    )


class EmailDeliveryStateError(RuntimeError):
    """SMTP accepted a message but its local terminal state could not be saved."""


def _claim_recipient(
    db: Database, campaign_id: int, now_iso: str
) -> dict[str, Any] | None:
    with db.transaction():
        campaign = db._conn.execute(
            "SELECT status FROM email_campaigns WHERE id = ?", (int(campaign_id),)
        ).fetchone()
        if not campaign or str(campaign["status"]) not in {"scheduled", "sending"}:
            return None
        platform_filter = platform_scope("creator_platform")
        row = db._conn.execute(
            f"""
            SELECT * FROM email_recipients
            WHERE campaign_id = ? AND status = 'pending'
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
              AND {platform_filter}
            ORDER BY id ASC LIMIT 1
            """,
            (int(campaign_id), now_iso),
        ).fetchone()
        if not row:
            return None
        cur = db._conn.execute(
            "UPDATE email_recipients SET status = 'sending', attempts = attempts + 1, "
            "claimed_at = ?, last_attempt_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (now_iso, now_iso, now_iso, int(row["id"])),
        )
        if cur.rowcount == 0:
            return None
        changed = db._conn.execute(
            "UPDATE email_campaigns SET status = 'sending', "
            "started_at = COALESCE(started_at, ?), updated_at = ? "
            "WHERE id = ? AND status IN ('scheduled', 'sending')",
            (now_iso, now_iso, int(campaign_id)),
        )
        if changed.rowcount == 0:
            raise RuntimeError("发件活动状态已变化，已回滚收件人领取")
        db._sync_email_creator_state_locked(
            str(row["creator_platform"]), str(row["creator_user_id"])
        )
    claimed = dict(row)
    claimed["attempts"] = int(row["attempts"] or 0) + 1
    claimed["status"] = "sending"
    claimed["claimed_at"] = now_iso
    claimed["last_attempt_at"] = now_iso
    return claimed


def _update_recipient(db: Database, recipient_id: int, **fields: Any) -> None:
    fields["updated_at"] = utc_now()
    sets = ", ".join(f"{key} = ?" for key in fields)
    with db._conn:
        db._conn.execute(
            f"UPDATE email_recipients SET {sets} WHERE id = ?",
            [*fields.values(), int(recipient_id)],
        )
    db.sync_email_creator_state_by_recipient(int(recipient_id))


def _record_delivery_updates(
    db: Database,
    campaign: dict[str, Any],
    recipient: dict[str, Any],
    message_id: str,
) -> None:
    try:
        db.audit(
            None,
            "email.sent",
            f"email_campaign:{campaign['id']}",
            details={
                "recipient_id": recipient["id"],
                "email": recipient["email"],
                "message_id": message_id,
            },
        )
    except Exception:
        logger.exception("email.sent audit failed for recipient %s", recipient["id"])
    if bool(campaign.get("auto_mark_contacted")):
        try:
            marked = db.mark_contacted_from_email(
                str(recipient["creator_platform"]),
                str(recipient["creator_user_id"]),
                note=f"自动发件：{campaign.get('name') or campaign['id']}",
                actor_user_id=campaign.get("created_by"),
            )
            if marked:
                db.audit(
                    None,
                    "email.auto_contacted",
                    f"{recipient['creator_platform']}:{recipient['creator_user_id']}",
                    details={"campaign_id": campaign["id"]},
                )
        except Exception:
            logger.exception(
                "auto contacted update failed for recipient %s", recipient["id"]
            )
    try:
        db.finish_email_campaign_if_done(int(campaign["id"]))
    except Exception:
        logger.exception("campaign completion update failed: %s", campaign["id"])


def _send_one(
    db: Database,
    campaign: dict[str, Any],
    recipient: dict[str, Any],
    now: datetime,
    sender: Callable[..., str],
    *,
    public_url: str = "",
    signature: dict[str, Any] | None = None,
) -> str:
    try:
        now_iso = now.isoformat()
        account = {
            "host": campaign["host"],
            "port": campaign["port"],
            "security": campaign["security"],
            "username": campaign["username"],
            "from_name": campaign["from_name"],
            "from_email": campaign["from_email"],
            "reply_to": campaign["reply_to"],
            "auth_method": campaign.get("auth_method") or "password",
            "oauth_tenant_id": campaign.get("oauth_tenant_id") or "",
            "oauth_client_id": campaign.get("oauth_client_id") or "",
        }
        message_id = str(recipient.get("message_id") or "").strip()
        if not message_id:
            message_id = make_msgid(domain=str(campaign["from_email"]).split("@")[-1])
            _update_recipient(db, int(recipient["id"]), message_id=message_id)
            recipient["message_id"] = message_id
        fingerprint = str(campaign.get("key_fingerprint") or "")
        current_fingerprint = key_fingerprint()
        if fingerprint and current_fingerprint and fingerprint != current_fingerprint:
            raise EmailKeyError("加密密钥与发件账号不匹配，请重新保存 SMTP 密码")
        password = get_smtp_credential(
            campaign,
            decrypt_secret(str(campaign.get("password_encrypted") or "")),
        )
        creator = db.get_creator(
            str(recipient["creator_platform"]), str(recipient["creator_user_id"])
        ) or {}
        context = creator_context(
            {
                **creator,
                "platform": recipient["creator_platform"],
                "user_id": recipient["creator_user_id"],
                "nickname": creator.get("nickname") or recipient["creator_nickname"],
            }
        )
        context.update(sender_context(campaign))
        subject = render_template(str(campaign.get("subject") or ""), context)
        body = render_template(str(campaign.get("body") or ""), context)
        headers: dict[str, str] = {}
        unsubscribe_url = ""
        contact = str(campaign.get("reply_to") or campaign.get("from_email") or "")
        if public_url:
            token = db.create_email_unsubscribe_token(
                email=str(recipient["email"]),
                creator_platform=str(recipient["creator_platform"]),
                creator_user_id=str(recipient["creator_user_id"]),
                campaign_id=int(campaign["id"]),
                recipient_id=int(recipient["id"]),
            )
            unsubscribe_url = (
                f"{public_url.rstrip('/')}/api/email/unsubscribe?token={token}"
            )
            headers["List-Unsubscribe"] = f"<{unsubscribe_url}>"
            headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        text_body, html_body = compose_email_bodies(
            body=body,
            signature=signature,
            public_url=public_url,
            unsubscribe_url=unsubscribe_url,
            contact=contact,
        )
        send_kwargs: dict[str, Any] = {
            "to": str(recipient["email"]),
            "subject": subject,
            "body": text_body,
            "message_id": message_id,
        }
        if html_body:
            send_kwargs["html_body"] = html_body
        if headers:
            send_kwargs["headers"] = headers
    except (EmailSendError, EmailKeyError):
        raise
    except Exception as exc:
        raise EmailSendError(
            "发送前准备失败，可稍后重试",
            kind="transient",
        ) from exc
    sender(account, password, **send_kwargs)
    tz = _account_timezone(campaign) or _campaign_timezone(campaign)
    sent_date = (now.astimezone(tz) if tz else now).date().isoformat()
    try:
        with db.transaction():
            cur = db._conn.execute(
                """
                UPDATE email_recipients SET status = 'sent', sent_at = ?, sent_date = ?,
                    message_id = ?, claimed_at = NULL, error_code = '',
                    error_message = '', next_attempt_at = NULL, updated_at = ?
                WHERE id = ? AND status = 'sending'
                """,
                (now_iso, sent_date, message_id, now_iso, int(recipient["id"])),
            )
            if cur.rowcount != 1:
                raise EmailDeliveryStateError("已发送邮件的本地状态不是发送中")
    except Exception as exc:
        logger.critical(
            "SMTP accepted recipient %s but sent state was not saved; automatic retry disabled",
            recipient["id"],
            exc_info=True,
        )
        try:
            _update_recipient(
                db,
                int(recipient["id"]),
                status="failed",
                claimed_at=None,
                error_code="unknown",
                error_message="SMTP 已接受，但本地发送状态保存失败，请人工确认是否送达",
                next_attempt_at=None,
            )
        except Exception:
            logger.exception(
                "failed to record unknown state for recipient %s", recipient["id"]
            )
        if isinstance(exc, EmailDeliveryStateError):
            raise
        raise EmailDeliveryStateError("SMTP 已返回成功，但发送状态保存失败") from exc
    db.sync_email_creator_state(
        str(recipient["creator_platform"]), str(recipient["creator_user_id"])
    )
    _record_delivery_updates(db, campaign, recipient, message_id)
    return message_id


def _handle_failure(
    db: Database,
    campaign: dict[str, Any],
    recipient: dict[str, Any],
    exc: Exception,
    attempts: int,
    now: datetime,
) -> str:
    kind = getattr(exc, "kind", "transient")
    message = str(exc)[:500]
    if kind == "auth":
        db.mark_email_account_auth_failed(int(campaign["account_id"]), message)
        db.pause_email_campaign(
            int(campaign["id"]), "发件账号认证失败，请更新密码或授权码后恢复"
        )
        _update_recipient(
            db,
            int(recipient["id"]),
            status="pending",
            claimed_at=None,
            error_code="auth",
            error_message=message,
            next_attempt_at=None,
        )
        outcome = "paused"
    elif kind == "config":
        db.pause_email_campaign(
            int(campaign["id"]),
            "发件配置错误，请检查 SMTP 主机/端口/加密方式后恢复",
        )
        _update_recipient(
            db,
            int(recipient["id"]),
            status="pending",
            claimed_at=None,
            error_code="config",
            error_message=message,
            next_attempt_at=None,
        )
        outcome = "paused"
    elif kind in {"permanent", "unknown"} or attempts >= MAX_ATTEMPTS:
        if kind == "unknown":
            message = f"发送结果未知，请先人工确认是否已收到邮件：{message}"[:500]
        _update_recipient(
            db,
            int(recipient["id"]),
            status="failed",
            claimed_at=None,
            error_code=kind,
            error_message=message,
            next_attempt_at=None,
        )
        outcome = "failed"
    else:
        backoff = RETRY_BACKOFF_SECONDS[
            min(attempts - 1, len(RETRY_BACKOFF_SECONDS) - 1)
        ]
        next_attempt = datetime.fromtimestamp(
            now.timestamp() + backoff, tz=timezone.utc
        ).isoformat()
        _update_recipient(
            db,
            int(recipient["id"]),
            status="pending",
            claimed_at=None,
            error_code=kind,
            error_message=message,
            next_attempt_at=next_attempt,
        )
        outcome = "retried"
    db.audit(
        None,
        "email.send_failed",
        f"email_campaign:{campaign['id']}",
        details={
            "recipient_id": recipient["id"],
            "email": recipient["email"],
            "kind": kind,
            "attempts": attempts,
            "error": message,
        },
    )
    if outcome == "failed":
        db.finish_email_campaign_if_done(int(campaign["id"]))
    return outcome


def _recover_stuck(db: Database, now: datetime) -> int:
    cutoff = (
        datetime.fromtimestamp(
            now.timestamp() - STUCK_MINUTES * 60, tz=timezone.utc
        ).isoformat()
    )
    with db._conn:
        rows = db._conn.execute(
            "SELECT DISTINCT campaign_id, creator_platform, creator_user_id "
            "FROM email_recipients "
            "WHERE status = 'sending' AND claimed_at IS NOT NULL AND claimed_at < ?",
            (cutoff,),
        ).fetchall()
        cur = db._conn.execute(
            "UPDATE email_recipients SET status = 'failed', claimed_at = NULL, "
            "error_code = 'unknown', "
            "error_message = '发送状态未知，请人工确认后重试', updated_at = ? "
            "WHERE status = 'sending' AND claimed_at IS NOT NULL AND claimed_at < ?",
            (now.isoformat(), cutoff),
        )
        changed = max(0, cur.rowcount)
    for row in rows:
        db.sync_email_creator_state(
            str(row["creator_platform"]), str(row["creator_user_id"])
        )
        db.finish_email_campaign_if_done(int(row["campaign_id"]))
    return changed


def run_once(
    db: Database,
    *,
    sender: Callable[..., str] = send_plain_email,
    now: datetime | None = None,
    max_sends: int = 5,
    max_attempts: int = 25,
    max_seconds: float = 60.0,
    cooldown_days: int = 30,
    creator_cooldown_days: int = 90,
    public_url: str = "",
    require_public_url: bool = False,
    heartbeat: Callable[[], None] | None = None,
) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    stats = {
        "sent": 0,
        "failed": 0,
        "retried": 0,
        "paused": 0,
        "recovered": 0,
        "skipped": 0,
        "processed": 0,
    }
    if require_public_url and not valid_public_url(public_url):
        return stats
    stats["recovered"] = _recover_stuck(db, now)
    signature = db.get_email_signature()
    campaigns = db._conn.execute(
        """
        SELECT c.*, a.id AS account_id, a.host, a.port, a.security, a.username,
               a.password_encrypted, a.key_fingerprint, a.from_name, a.from_email,
               a.auth_method, a.oauth_tenant_id, a.oauth_client_id,
               a.reply_to, a.daily_limit AS account_daily_limit,
               a.last_test_at AS account_last_test_at,
               a.last_test_error AS account_last_test_error,
               a.min_interval_seconds AS account_min_interval,
               a.label AS account_label, a.sender_title, a.sender_wechat,
               a.sender_contact_name,
               a.timezone AS account_timezone,
               a.window_start AS account_window_start,
               a.window_end AS account_window_end,
               a.weekdays AS account_weekdays,
               a.jitter_seconds AS account_jitter_seconds,
               a.auto_mark_contacted AS account_auto_mark_contacted,
               a.enabled AS account_enabled, a.auth_error AS account_auth_error,
               u.role AS creator_role, u.can_send_email AS creator_can_send_email,
               u.disabled AS creator_disabled
        FROM email_campaigns c
        JOIN email_accounts a ON a.id = c.account_id
        LEFT JOIN users u ON u.id = c.created_by
        WHERE c.status IN ('scheduled', 'sending')
        ORDER BY COALESCE(
            (SELECT MAX(r.last_attempt_at) FROM email_recipients r
             WHERE r.campaign_id = c.id), ''
        ) ASC, c.id ASC
        """
    ).fetchall()
    started = time.monotonic()
    sent_total = 0
    attempted = 0
    blocked_accounts: set[int] = set()
    for raw in campaigns:
        if (
            sent_total >= max_sends
            or attempted >= max_attempts
            or time.monotonic() - started >= max_seconds
        ):
            break
        campaign = dict(raw)
        account_id = int(campaign["account_id"])
        if account_id in blocked_accounts:
            continue
        if campaign.get("policy_mode") == "account":
            campaign.update(
                timezone=campaign["account_timezone"],
                window_start=campaign["account_window_start"],
                window_end=campaign["account_window_end"],
                weekdays=campaign["account_weekdays"],
                interval_seconds=campaign["account_min_interval"],
                jitter_seconds=campaign["account_jitter_seconds"],
                daily_limit=campaign["account_daily_limit"],
                auto_mark_contacted=campaign["account_auto_mark_contacted"],
            )
        if not bool(campaign.get("account_enabled")):
            db.pause_email_campaign(int(campaign["id"]), "发件账号已停用")
            stats["paused"] += 1
            continue
        if str(campaign.get("account_auth_error") or "").strip():
            db.pause_email_campaign(
                int(campaign["id"]), "发件账号认证失败，请更新密码后恢复"
            )
            stats["paused"] += 1
            continue
        if not campaign.get("account_last_test_at") or str(
            campaign.get("account_last_test_error") or ""
        ).strip():
            db.pause_email_campaign(
                int(campaign["id"]), "发件账号连接配置已变更，请重新测试后恢复"
            )
            stats["paused"] += 1
            continue
        if campaign.get("created_by") is not None:
            creator_active = (
                not bool(campaign.get("creator_disabled"))
                and (
                    str(campaign.get("creator_role") or "") == "admin"
                    or bool(campaign.get("creator_can_send_email"))
                )
            )
            if not creator_active:
                db.pause_email_campaign(
                    int(campaign["id"]), "创建人已无发件权限或已停用"
                )
                stats["paused"] += 1
                continue
        ready, _reason = _campaign_ready(db, campaign, now)
        if not ready:
            continue
        recipient = _claim_recipient(db, int(campaign["id"]), now_iso)
        if not recipient:
            db.finish_email_campaign_if_done(int(campaign["id"]))
            continue
        attempted += 1
        current_campaign = db._conn.execute(
            "SELECT status FROM email_campaigns WHERE id = ?", (int(campaign["id"]),)
        ).fetchone()
        if not current_campaign or str(current_campaign["status"]) not in (
            "scheduled",
            "sending",
        ):
            if current_campaign and str(current_campaign["status"]) == "cancelled":
                _update_recipient(
                    db,
                    int(recipient["id"]),
                    status="skipped",
                    claimed_at=None,
                    error_code="cancelled",
                    error_message="已随发件活动取消",
                    next_attempt_at=None,
                )
            else:
                _release_recipient(db, int(recipient["id"]))
            continue
        creator_row = db.get_creator(
            str(recipient["creator_platform"]), str(recipient["creator_user_id"])
        )
        if (
            not creator_row
            or (
                str(creator_row.get("cooperation_status") or "").strip()
                or "not_contacted"
            )
            != "not_contacted"
        ):
            _update_recipient(
                db,
                int(recipient["id"]),
                status="skipped",
                claimed_at=None,
                error_code="status_changed",
                error_message="达人合作状态已变化，不再发送",
                next_attempt_at=None,
            )
            db.finish_email_campaign_if_done(int(campaign["id"]))
            stats["skipped"] += 1
            continue
        adopted = db._conn.execute(
            "SELECT 1 FROM creator_rounds WHERE platform = ? AND user_id = ? "
            "AND status = 'adopted' LIMIT 1",
            (
                str(recipient["creator_platform"]),
                str(recipient["creator_user_id"]),
            ),
        ).fetchone()
        if not adopted:
            _update_recipient(
                db,
                int(recipient["id"]),
                status="skipped",
                claimed_at=None,
                error_code="not_adopted",
                error_message="达人未采用，不再发送",
                next_attempt_at=None,
            )
            db.finish_email_campaign_if_done(int(campaign["id"]))
            stats["skipped"] += 1
            continue
        if _is_suppressed(db, str(recipient["email"])):
            _update_recipient(
                db,
                int(recipient["id"]),
                status="skipped",
                claimed_at=None,
                error_code="suppressed",
                error_message="邮箱在退订名单",
                next_attempt_at=None,
            )
            db.audit(
                None,
                "email.skipped_suppressed",
                f"email_campaign:{campaign['id']}",
                details={"recipient_id": recipient["id"], "email": recipient["email"]},
            )
            db.finish_email_campaign_if_done(int(campaign["id"]))
            stats["skipped"] += 1
            continue
        if _recently_emailed(
            db,
            str(recipient["email"]),
            days=cooldown_days,
            exclude_campaign_id=int(campaign["id"]),
            now=now,
        ):
            _update_recipient(
                db,
                int(recipient["id"]),
                status="skipped",
                claimed_at=None,
                error_code="cooldown",
                error_message="该邮箱在冷却期内已发送过邮件",
                next_attempt_at=None,
            )
            db.audit(
                None,
                "email.skipped_cooldown",
                f"email_campaign:{campaign['id']}",
                details={"recipient_id": recipient["id"], "email": recipient["email"]},
            )
            db.finish_email_campaign_if_done(int(campaign["id"]))
            stats["skipped"] += 1
            continue
        if _recently_emailed_creator(
            db,
            str(recipient["creator_platform"]),
            str(recipient["creator_user_id"]),
            days=creator_cooldown_days,
            exclude_campaign_id=int(campaign["id"]),
            now=now,
        ):
            _update_recipient(
                db,
                int(recipient["id"]),
                status="skipped",
                claimed_at=None,
                error_code="creator_cooldown",
                error_message="该达人在冷却期内已发送过邮件",
                next_attempt_at=None,
            )
            db.audit(
                None,
                "email.skipped_creator_cooldown",
                f"email_campaign:{campaign['id']}",
                details={"recipient_id": recipient["id"]},
            )
            db.finish_email_campaign_if_done(int(campaign["id"]))
            stats["skipped"] += 1
            continue
        try:
            if heartbeat is not None:
                try:
                    heartbeat()
                except Exception:
                    logger.exception("email worker heartbeat update failed")
            _send_one(
                db,
                campaign,
                recipient,
                now,
                sender,
                public_url=public_url,
                signature=signature,
            )
            if heartbeat is not None:
                try:
                    heartbeat()
                except Exception:
                    logger.exception("email worker heartbeat update failed")
            stats["sent"] += 1
            sent_total += 1
        except EmailKeyError as exc:
            db.pause_email_campaign(
                int(campaign["id"]), "加密密钥缺失或不匹配，请重新保存 SMTP 密码"
            )
            _update_recipient(
                db,
                int(recipient["id"]),
                status="pending",
                claimed_at=None,
                error_code="key",
                error_message="邮件加密密钥不可用，请管理员检查配置",
                next_attempt_at=None,
            )
            stats["paused"] += 1
            blocked_accounts.add(account_id)
        except EmailDeliveryStateError:
            stats["failed"] += 1
        except EmailSendError as exc:
            outcome = _handle_failure(
                db, campaign, recipient, exc, int(recipient["attempts"]), now
            )
            stats[outcome] = stats.get(outcome, 0) + 1
            if outcome == "paused":
                blocked_accounts.add(account_id)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("email send failed with an unexpected error: %s", exc)
            outcome = _handle_failure(
                db,
                campaign,
                recipient,
                EmailSendError(f"内部错误，发送结果未知: {exc}", kind="unknown"),
                int(recipient["attempts"]),
                now,
            )
            stats[outcome] = stats.get(outcome, 0) + 1
    stats["processed"] = attempted
    return stats


def _configure_logging(settings: Settings) -> None:
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    try:
        log_dir = settings.output_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_dir / "email_worker.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    except OSError:
        logger.addHandler(logging.StreamHandler())


def start_email_worker(settings: Settings) -> None:
    _configure_logging(settings)
    owner = f"{uuid.uuid4().hex}"
    with Database(settings.output_dir) as db:
        while True:
            now = utc_now()
            try:
                if not db.renew_email_worker(owner, now=now):
                    if not db.acquire_email_worker(
                        owner, now=now, stale_seconds=WORKER_STALE_SECONDS
                    ):
                        time.sleep(TICK_SECONDS)
                        continue
                if not valid_public_url(settings.public_url):
                    try:
                        db.record_email_worker_tick(owner)
                    except Exception:
                        logger.exception("email worker heartbeat update failed")
                    time.sleep(TICK_SECONDS)
                    continue
                stats = run_once(
                    db,
                    cooldown_days=settings.email_cooldown_days,
                    creator_cooldown_days=settings.email_creator_cooldown_days,
                    public_url=settings.public_url,
                    require_public_url=True,
                    heartbeat=lambda: db.renew_email_worker(owner),
                )
                try:
                    db.record_email_worker_tick(owner)
                except Exception:
                    logger.exception("email worker heartbeat update failed")
                if any(value for value in stats.values()):
                    logger.info("email worker stats: %s", stats)
            except Exception as exc:
                logger.exception("email worker tick failed")
                try:
                    db.record_email_worker_tick(owner, str(exc))
                except Exception:
                    logger.exception("email worker heartbeat update failed")
            time.sleep(TICK_SECONDS)
