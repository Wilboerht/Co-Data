# ruff: noqa: F401,F405
from __future__ import annotations

import csv
import hashlib
import html
import io
import hmac
import json
import logging
import mimetypes
import sqlite3
import os
import sys
import threading
import time
import re
import shutil
import tempfile
import uuid
import zipfile
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Annotated, Any, Generator, Iterable
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from dotenv import set_key
from starlette.concurrency import run_in_threadpool
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field, StringConstraints
from .schemas import *  # noqa: F401,F403
from .state import *  # noqa: F401,F403
from .state import _env_holder, _settings_holder
from .dependencies import *  # noqa: F401,F403
from .middleware import *  # noqa: F401,F403
from .exporting import *  # noqa: F401,F403
from .serializers import *  # noqa: F401,F403
from starlette.background import BackgroundTask
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from zoneinfo import ZoneInfo

from ..api import DOUYIN_COST, XHS_COST, DataFlowAPI, RnoteAPI
from ..auth import (
    CSRF_HEADER,
    ROLES,
    SESSION_COOKIE,
    LoginRateLimiter,
    hash_password,
    hash_session_token,
    new_csrf_token,
    new_session_token,
    normalize_username,
    session_expiry,
    validate_password,
    validate_username,
    verify_dummy_password,
    verify_password,
)
from ..client import DataFlowClient, RnoteClient
from ..config import PROJECT_ROOT, Settings, load_settings, runtime_env_path, valid_public_url
from ..cooperation_statuses import (
    COOPERATION_OPEN_CODES,
    COOPERATION_STATUS_CODES,
    COOPERATION_STATUS_DEFS,
    COOPERATION_STATUS_LABELS,
    normalize_cooperation_status,
)
from ..db import (
    Database,
    JobBusyError,
    SCHEMA_VERSION,
    normalize_email_address,
)
from ..diagnostics import config_warnings
from ..email_crypto import (
    EmailKeyError,
    decrypt_secret,
    encrypt_secret,
    key_fingerprint,
)
from ..email_sender import (
    EmailSendError,
    get_smtp_credential,
    test_smtp,
    validate_microsoft_oauth_account,
)
from ..email_signature import compose_email_bodies, signature_logo_url
from ..email_worker import start_email_worker
from ..email_templates import (
    TEMPLATE_VARIABLES,
    VARIABLE_PATTERN,
    creator_context,
    render_template,
    sender_context,
)
from ..normalize import (
    as_optional_int,
    format_fans_wan,
    normalize_tier_label,
    split_tags,
)
from ..platform_scope import VISIBLE_PLATFORM_CODES, is_visible_platform
from ..platforms import PlatformConfigError, load_registry
from ..processes import pid_alive
from ..providers import build_provider
from ..panel.queries import EXPORT_COLUMNS, JOB_STATUS_LABELS, PLATFORM_LABELS, ROUND_STATUS_LABELS
from ..panel.runner import start_round_job, terminate_job_process
from ..lead_statuses import (
    LEAD_IDENTITY_DEFS,
    LEAD_IDENTITY_LABELS,
    LEAD_SOURCE_CODES,
    LEAD_SOURCE_LABELS,
    LEAD_STATUS_CODES,
    LEAD_STATUS_DEFS,
    LEAD_STATUS_LABELS,
    normalize_lead_source,
    normalize_lead_status,
)
from ..lead_identity import LeadIdentityMismatch, verify_lead_identity
from ..leads import convert_lead
from ..matching import match_lead_against_creators
from ..statuses import STATUS_CODES, STATUS_DEFS, STATUS_LABELS, normalize_status
from ..storage import unwrap_data



login_limiter = LoginRateLimiter(
    max_attempts=settings.max_login_attempts,
    window_seconds=settings.login_window_minutes * 60,
)
action_limiter = LoginRateLimiter(max_attempts=60, window_seconds=60)


def _enforce_action_limit(key: str) -> None:
    bucket = f"action:{key}"
    if action_limiter.blocked(bucket):
        retry = action_limiter.retry_after(bucket)
        raise HTTPException(
            429,
            "操作过于频繁，请稍后再试",
            headers={"Retry-After": str(retry or 1)},
        )
    action_limiter.fail(bucket)










def _prune_runtime_logs(retention_days: int) -> list[str]:
    log_dir = settings.output_dir / "logs"
    if not log_dir.exists():
        return []
    cutoff = datetime.now().timestamp() - max(1, retention_days) * 86400
    errors: list[str] = []
    for path in log_dir.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError as exc:
            errors.append(f"{path.name}: {exc}")
    return errors


def _run_maintenance() -> None:
    with Database(settings.output_dir) as db:
        db.reconcile_stale_jobs(settings.job_stale_minutes)
        db.prune_maintenance(settings.audit_retention_days)
        db.prune_raw_and_calls(
            settings.raw_retention_days, settings.api_call_retention_days
        )
        db.prune_backups(
            settings.backup_retention_days,
            settings.backup_retention_count,
            apply=True,
        )
        db.prune_trash(settings.log_retention_days)
    for error in _prune_runtime_logs(settings.log_retention_days):
        print(f"[maintenance] log prune failed: {error}", file=sys.stderr)


def _maintenance_loop() -> None:
    while True:
        time.sleep(24 * 60 * 60)
        try:
            _run_maintenance()
        except Exception:
            maintenance_logger.exception("daily maintenance failed")


def reconcile_jobs_on_startup() -> None:
    for warning in config_warnings(settings):
        print(f"[config] {warning}", file=sys.stderr)
    _run_maintenance()
    threading.Thread(
        target=_maintenance_loop, name="codata-maintenance", daemon=True
    ).start()










_SECRET_QUERY_RE = re.compile(
    r"([?&](?:token|api_?key|apikey|access_token|auth)=)[^&\s\"']+", re.IGNORECASE
)


def _public_error(exc: Any) -> str:
    text = str(exc or "")
    text = _SECRET_QUERY_RE.sub(r"\1***", text)
    text = re.sub(r"(https?://[^\s?#\"']+)\?[^\s\"']*", r"\1", text)
    return text[:300]
















































































































































def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "disabled": bool(user.get("disabled")),
        "can_collect": bool(user.get("can_collect")),
        "can_edit_leads": bool(user.get("can_edit_leads")),
        "can_send_email": bool(user.get("can_send_email")),
        "must_change_password": bool(user.get("must_change_password")),
        "auth_source": user.get("auth_source") or "password",
        "created_at": user.get("created_at"),
        "updated_at": user.get("updated_at"),
        "last_login_at": user.get("last_login_at"),
    }












































def _settings_payload(include_paths: bool = False) -> dict[str, Any]:
    registry = None
    platforms_payload: list[dict[str, Any]] = []
    providers_payload: list[dict[str, Any]] = []
    xhs_cost = XHS_COST
    douyin_cost = DOUYIN_COST
    credentials_ok = bool(settings.host and settings.token)
    try:
        registry = load_registry(settings)
        platforms_payload = [
            item
            for item in registry.public_platforms()
            if item.get("code") in VISIBLE_PLATFORM_CODES
        ]
        providers_payload = registry.public_providers()
        credentials_ok = any(
            option.ready
            for platform in registry.platforms.values()
            if platform.enabled
            for option in platform.providers.values()
        )
        option = registry.cheapest("xhs")
        if option:
            xhs_cost = option.search.price.tokens(registry.usd_cny, registry.token_cny)
        douyin_option = registry.cheapest("douyin")
        if douyin_option:
            douyin_cost = douyin_option.search.price.tokens(
                registry.usd_cny, registry.token_cny
            )
    except PlatformConfigError:
        credentials_ok = False
    return {
        "host": settings.host,
        "token_configured": bool(settings.token),
        "rnote_host": settings.rnote_host,
        "rnote_token_configured": bool(settings.rnote_api_key),
        "output_dir": str(settings.output_dir) if include_paths else "",
        "cache_days": settings.cache_days,
        "xhs_cost": xhs_cost,
        "douyin_cost": douyin_cost,
        "token_cny": settings.token_cny,
        "usd_cny": settings.usd_cny,
        "credentials_ok": credentials_ok,
        "providers": providers_payload,
        "platforms": platforms_payload,
        "default_provider": platforms_payload[0].get("default_provider") if platforms_payload else None,
        "email_public_url": settings.public_url,
        "email_public_url_valid": valid_public_url(settings.public_url),
        "email_smtp_allow_plaintext": _plaintext_smtp_allowed(),
    }























def _email_account_payload(row: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
    scope = str(row.get("scope") or "personal")
    is_shared = scope == "shared"
    can_manage = (
        actor.get("role") == "admin"
        if is_shared
        else int(row.get("owner_user_id") or 0) == int(actor["id"])
    )
    return {
        "id": row.get("id"),
        "scope": scope,
        "owner_user_id": row.get("owner_user_id"),
        "label": row.get("label") or "",
        "from_name": row.get("from_name") or "",
        "from_email": row.get("from_email") or "",
        "reply_to": row.get("reply_to") or "",
        "host": row.get("host") or "",
        "port": row.get("port"),
        "security": row.get("security") or "starttls",
        "username": row.get("username") or "",
        "auth_method": row.get("auth_method") or "password",
        "oauth_tenant_id": row.get("oauth_tenant_id") or "",
        "oauth_client_id": row.get("oauth_client_id") or "",
        "daily_limit": row.get("daily_limit"),
        "min_interval_seconds": int(row.get("min_interval_seconds") or 60),
        "template_subject": row.get("template_subject") or "",
        "template_body": row.get("template_body") or "",
        "sender_title": row.get("sender_title") or "",
        "sender_wechat": row.get("sender_wechat") or "",
        "sender_contact_name": row.get("sender_contact_name") or "",
        "timezone": row.get("timezone") or "Asia/Shanghai",
        "window_start": row.get("window_start") or "09:00",
        "window_end": row.get("window_end") or "18:00",
        "weekdays": (
            json.loads(row.get("weekdays") or "[1,2,3,4,5]")
            if isinstance(row.get("weekdays"), str)
            else [1, 2, 3, 4, 5]
        ),
        "jitter_seconds": int(row.get("jitter_seconds") or 0),
        "auto_mark_contacted": bool(row.get("auto_mark_contacted")),
        "paused_campaigns": int(row.get("paused_campaigns") or 0),
        "recoverable_campaigns": int(row.get("recoverable_campaigns") or 0),
        "enabled": bool(row.get("enabled")),
        "has_password": bool(row.get("password_encrypted")),
        "last_test_at": row.get("last_test_at"),
        "last_test_error": row.get("last_test_error") or "",
        "auth_failed_at": row.get("auth_failed_at"),
        "auth_error": row.get("auth_error") or "",
        "can_manage": can_manage,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _email_account_for_actor(
    db: Database, account_id: int, actor: dict[str, Any]
) -> dict[str, Any] | None:
    row = db.get_email_account(account_id)
    if not row:
        return None
    if row.get("scope") == "shared":
        return row
    if int(row.get("owner_user_id") or 0) != int(actor["id"]):
        return None
    return row


def _require_email_account_manager(row: dict[str, Any], actor: dict[str, Any]) -> None:
    if row.get("scope") == "shared":
        if actor.get("role") != "admin":
            raise HTTPException(403, "共享发件账号只能由管理员修改")
        return
    if int(row.get("owner_user_id") or 0) != int(actor["id"]):
        raise HTTPException(404, "发件账号不存在")




def _validate_email_template(subject: str, body: str) -> None:
    allowed = {name for name, _label in TEMPLATE_VARIABLES}
    unknown = sorted(
        (
            set(VARIABLE_PATTERN.findall(str(subject or "")))
            | set(VARIABLE_PATTERN.findall(str(body or "")))
        )
        - allowed
    )
    if unknown:
        raise HTTPException(400, f"模板包含未知变量：{'、'.join(unknown)}")


def _email_asset_root() -> Path:
    return settings.output_dir / "email_assets"


def _signature_payload(row: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
    logo_url = signature_logo_url(row, settings.public_url)
    if not logo_url and row.get("logo_path"):
        logo_url = f"/api/email/signature/logo?v={quote(str(row.get('updated_at') or ''), safe='')}"
    return {
        "enabled": bool(row.get("enabled")),
        "brand_name": row.get("brand_name") or "",
        "tagline": row.get("tagline") or "",
        "website": row.get("website") or "",
        "contact_email": row.get("contact_email") or "",
        "contact_phone": row.get("contact_phone") or "",
        "contact_wechat": row.get("contact_wechat") or "",
        "address": row.get("address") or "",
        "footer_text": row.get("footer_text") or "",
        "accent_color": row.get("accent_color") or "#1c1917",
        "logo_url": logo_url,
        "logo_content_type": row.get("logo_content_type") or "",
        "updated_at": row.get("updated_at") or "",
        "can_manage": actor.get("role") == "admin",
    }


def _validate_signature_payload(payload: EmailSignatureUpdateRequest) -> dict[str, Any]:
    website = str(payload.website or "").strip()
    if website:
        parsed = urlparse(website)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HTTPException(400, "官网必须是 http/https 地址")
    contact = str(payload.contact_email or "").strip()
    if contact:
        try:
            contact = normalize_email_address(contact)
        except ValueError as exc:
            raise HTTPException(400, "联系邮箱格式不正确") from exc
    accent = str(payload.accent_color or "#1c1917").strip()
    if not re.match(r"^#[0-9a-fA-F]{6}$", accent):
        raise HTTPException(400, "强调色必须是 #RRGGBB")
    return {
        "enabled": bool(payload.enabled),
        "brand_name": str(payload.brand_name or "").strip()[:120],
        "tagline": str(payload.tagline or "").strip()[:200],
        "website": website[:500],
        "contact_email": contact,
        "contact_phone": str(payload.contact_phone or "").strip()[:60],
        "contact_wechat": str(payload.contact_wechat or "").strip()[:80],
        "address": str(payload.address or "").strip()[:300],
        "footer_text": str(payload.footer_text or "").strip()[:300],
        "accent_color": accent.lower(),
    }


def _detect_logo_type(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    raise HTTPException(400, "Logo 只支持 PNG、JPEG 或 WebP")


def _account_policy(
    row: dict[str, Any],
    payload: Any | None = None,
    *,
    creating: bool = False,
) -> dict[str, Any]:
    def value(name: str, default: Any) -> Any:
        if payload is not None:
            current = getattr(payload, name, None)
            if current is not None:
                return current
        if creating:
            return default
        return row.get(name, default)

    try:
        raw_weekdays = value("weekdays", [1, 2, 3, 4, 5])
        if isinstance(raw_weekdays, str):
            raw_weekdays = json.loads(raw_weekdays)
        weekdays = [int(day) for day in raw_weekdays]
    except (TypeError, ValueError):
        raise HTTPException(400, "发送星期格式无效")
    schedule = _validate_email_schedule(
        timezone=str(value("timezone", "Asia/Shanghai")),
        window_start=str(value("window_start", "09:00")),
        window_end=str(value("window_end", "18:00")),
        weekdays=weekdays,
        interval_seconds=60,
        jitter_seconds=int(value("jitter_seconds", 30) or 0),
        daily_limit=1,
    )
    subject = str(value("template_subject", "") or "").strip()[:200]
    body = str(value("template_body", "") or "")
    _validate_email_template(subject, body)
    return {
        "template_subject": subject,
        "template_body": body,
        "timezone": schedule["timezone"],
        "window_start": schedule["window_start"],
        "window_end": schedule["window_end"],
        "weekdays": schedule["weekdays"],
        "jitter_seconds": schedule["jitter_seconds"],
        "auto_mark_contacted": bool(value("auto_mark_contacted", True)),
    }

def _plaintext_smtp_allowed() -> bool:
    return os.getenv("CODATA_SMTP_ALLOW_PLAINTEXT", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _account_password(row: dict[str, Any]) -> str:
    fingerprint = key_fingerprint()
    stored = str(row.get("key_fingerprint") or "")
    if stored and fingerprint and stored != fingerprint:
        raise HTTPException(400, "加密密钥与账号不匹配，请重新保存 SMTP 密码")
    try:
        return decrypt_secret(str(row.get("password_encrypted") or ""))
    except EmailKeyError as exc:
        raise HTTPException(400, "邮件加密密钥不可用，请联系管理员") from exc

































def _validate_email_schedule(
    *,
    timezone: str,
    window_start: str,
    window_end: str,
    weekdays: list[int],
    interval_seconds: int,
    jitter_seconds: int,
    daily_limit: int,
    scheduled_start: str | None = None,
) -> dict[str, Any]:
    try:
        ZoneInfo(timezone)
    except Exception as exc:
        raise HTTPException(400, "时区无效") from exc
    time_pattern = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    if not time_pattern.match(window_start) or not time_pattern.match(window_end):
        raise HTTPException(400, "发送时段格式应为 HH:MM")
    if window_start >= window_end:
        raise HTTPException(400, "发送时段开始时间必须早于结束时间")
    unique_days = sorted({int(day) for day in weekdays})
    if not unique_days or any(day < 1 or day > 7 for day in unique_days):
        raise HTTPException(400, "发送星期应使用 1（周一）至 7（周日）")
    start_value = None
    if scheduled_start:
        try:
            start_value = datetime.fromisoformat(scheduled_start.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(400, "计划开始时间格式无效") from exc
        start_value = start_value.isoformat()
    return {
        "scheduled_start": start_value,
        "timezone": timezone,
        "window_start": window_start,
        "window_end": window_end,
        "weekdays": json.dumps(unique_days),
        "interval_seconds": max(1, min(3600, int(interval_seconds))),
        "jitter_seconds": max(0, min(600, int(jitter_seconds))),
        "daily_limit": max(0, min(500, int(daily_limit))),
    }


def _campaign_for_actor(
    db: Database, campaign_id: int, actor: dict[str, Any]
) -> dict[str, Any] | None:
    row = db.email_campaign_detail(campaign_id)
    if not row:
        return None
    if actor.get("role") != "admin" and int(row.get("created_by") or 0) != int(actor["id"]):
        return None
    return row


def _campaign_payload(row: dict[str, Any]) -> dict[str, Any]:
    try:
        weekdays = json.loads(row.get("weekdays") or "[1,2,3,4,5]")
    except ValueError:
        weekdays = [1, 2, 3, 4, 5]
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "account_id": row.get("account_id"),
        "account_label": row.get("account_label") or "",
        "account_from_email": row.get("account_from_email") or "",
        "account_scope": row.get("account_scope") or "",
        "subject": row.get("subject") or "",
        "body": row.get("body") or "",
        "status": row.get("status") or "draft",
        "scheduled_start": row.get("scheduled_start"),
        "timezone": row.get("timezone") or "Asia/Shanghai",
        "window_start": row.get("window_start") or "09:00",
        "window_end": row.get("window_end") or "18:00",
        "weekdays": weekdays if isinstance(weekdays, list) else [1, 2, 3, 4, 5],
        "interval_seconds": int(row.get("interval_seconds") or 60),
        "jitter_seconds": int(row.get("jitter_seconds") or 0),
        "daily_limit": int(row.get("daily_limit") or 0),
        "auto_mark_contacted": bool(row.get("auto_mark_contacted")),
        "recipients": int(row.get("recipients") or 0),
        "sent": int(row.get("sent") or 0),
        "failed": int(row.get("failed") or 0),
        "skipped_count": int(row.get("skipped") or 0),
        "created_by": row.get("created_by"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "paused_reason": row.get("paused_reason") or "",
    }



















































def _unsubscribe_page(title: str, message: str, *, token: str = "", confirm: bool = False) -> str:
    safe_title = html.escape(str(title or ""))
    safe_message = html.escape(str(message or ""))
    safe_token = html.escape(str(token or ""), quote=True)
    form = ""
    if confirm:
        form = (
            f'<form method="post" action="/api/email/unsubscribe?token={safe_token}">'
            '<button type="submit">确认退订</button></form>'
        )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:#f5f5f4;
color:#1c1917;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
main{{background:#fff;padding:40px;border-radius:16px;max-width:420px;width:90%;
box-shadow:0 10px 30px rgba(0,0,0,.08);text-align:center}}
h1{{font-size:20px;margin:0 0 12px}}p{{color:#57534e;line-height:1.6}}
button{{margin-top:24px;padding:10px 24px;border:0;border-radius:999px;
background:#1c1917;color:#fff;font-size:14px;cursor:pointer}}
</style></head><body><main><h1>{safe_title}</h1><p>{safe_message}</p>{form}</main></body></html>"""






def _template_for_actor(
    db: Database, template_id: int, actor: dict[str, Any]
) -> dict[str, Any]:
    row = db.get_email_template_record(template_id)
    if not row:
        raise HTTPException(404, "模板不存在")
    if row.get("scope") == "shared":
        return row
    if int(row.get("owner_user_id") or 0) != int(actor["id"]):
        raise HTTPException(404, "模板不存在")
    return row


def _can_manage_template(row: dict[str, Any], actor: dict[str, Any]) -> bool:
    if row.get("scope") == "shared":
        return actor.get("role") == "admin"
    return int(row.get("owner_user_id") or 0) == int(actor["id"])


def _template_record_payload(
    row: dict[str, Any], actor: dict[str, Any]
) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "subject": row.get("subject") or "",
        "body": row.get("body") or "",
        "scope": row.get("scope") or "shared",
        "owner_user_id": row.get("owner_user_id"),
        "is_default": bool(row.get("is_default")),
        "can_manage": _can_manage_template(row, actor),
        "updated_at": row.get("updated_at") or "",
    }



































def _fetch_balance(target: Settings, provider: str = "dataflow") -> dict[str, Any]:
    if provider == "rnote":
        with RnoteClient(target) as client:
            payload = RnoteAPI(client).balance()
        data = unwrap_data(payload)
        raw = data.get("balance") if isinstance(data, dict) else None
        if raw is None and isinstance(data, dict) and isinstance(data.get("data"), dict):
            raw = data["data"].get("balance")
        try:
            remaining_native = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            remaining_native = None
        token_value = (
            int(remaining_native * target.usd_cny / target.token_cny)
            if remaining_native is not None and target.token_cny > 0
            else None
        )
        return {
            "remaining": token_value,
            "remaining_native": remaining_native,
            "currency": "USD",
            "tokens": token_value,
            "text": f"剩余 ${remaining_native:.6f}（约 {token_value} token）"
            if remaining_native is not None
            else "验证成功",
        }
    with DataFlowClient(target) as client:
        payload = DataFlowAPI(client).balance()
    data = unwrap_data(payload)
    raw_remaining = data.get("remaining_calls") if isinstance(data, dict) else None
    remaining_tokens = as_optional_int(raw_remaining)
    return {
        "remaining": remaining_tokens,
        "remaining_native": remaining_tokens,
        "currency": "token",
        "tokens": remaining_tokens,
        "text": f"剩余 {remaining_tokens} token（后台约 10 分钟刷新一次）" if remaining_tokens is not None else "验证成功",
    }








def _fetch_extra_balance(provider_id: str) -> dict[str, Any]:
    registry = load_registry(settings)
    provider = registry.provider(provider_id)
    if not provider.configured:
        return {"remaining": None, "text": "未配置 API Key", "currency": provider.balance_currency}
    option = None
    platform_code = "xhs"
    for platform in registry.platforms.values():
        if provider_id in platform.providers:
            option = platform.providers[provider_id]
            platform_code = platform.code
            break
    if option is None:
        return {"remaining": None, "text": "未找到该服务商的平台配置", "currency": provider.balance_currency}
    candidate = build_provider(settings, option, platform_code)
    try:
        if not getattr(candidate, "supports_balance", False):
            return {"remaining": None, "text": f"{provider.label} 未提供余额接口", "currency": provider.balance_currency}
        result = candidate.balance()
        return {
            "remaining": result.remaining_tokens,
            "remaining_native": float(result.remaining_native)
            if result.remaining_native is not None
            else None,
            "currency": result.currency,
            "tokens": result.remaining_tokens,
            "text": result.text,
        }
    finally:
        candidate.close()




















def _validated_statuses(value: str | None) -> list[str]:
    codes: list[str] = []
    for item in _csv(value):
        code = normalize_status(item, default="")
        if code not in STATUS_CODES:
            raise HTTPException(400, "无效的采用状态筛选")
        codes.append(code)
    return codes


def _validated_cooperation_filters(value: str | None) -> list[str]:
    codes: list[str] = []
    for item in _csv(value):
        if item == "none":
            codes.append("none")
            continue
        code = normalize_cooperation_status(item, default="")
        if code not in COOPERATION_STATUS_CODES:
            raise HTTPException(400, "无效的合作状态筛选")
        codes.append(code)
    return codes


def _validated_owner_filter(value: str | None) -> str | None:
    if value in (None, "", "all"):
        return None
    if value == "unassigned" or value.isdigit():
        return value
    raise HTTPException(400, "无效的负责人筛选")


def _validated_lead_statuses(value: str | None) -> list[str]:
    codes: list[str] = []
    for item in _csv(value):
        code = normalize_lead_status(item, default="")
        if code not in LEAD_STATUS_CODES:
            raise HTTPException(400, "无效的线索状态筛选")
        codes.append(code)
    return codes


def _all_creator_filters(
    status: str | None,
    tier: str | None,
    direction: str | None,
    source: str | None,
    cooperation: str | None = None,
    cooperation_stale_days: int | None = None,
) -> dict[str, Any]:
    return {
        "statuses": _validated_statuses(status),
        "tiers": _csv(tier),
        "directions": _csv(direction),
        "sources": _csv(source),
        "cooperation": _validated_cooperation_filters(cooperation),
        "cooperation_stale_days": cooperation_stale_days,
    }












def _ensure_creator_exists(
    db: Database,
    round_id: int,
    platform: str,
    user_id: str,
) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    owner = db.creator_owner(round_id, platform, user_id)
    if not owner:
        raise HTTPException(404, "达人不存在")
    return owner




























































































































def _acquire_web_lock(output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / ".codata-web.lock"
    payload = json.dumps(
        {"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()},
        ensure_ascii=False,
    )
    for _attempt in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            return lock_path
        except FileExistsError:
            existing: dict[str, Any] = {}
            for _ in range(10):
                try:
                    existing = json.loads(lock_path.read_text(encoding="utf-8"))
                    if int(existing.get("pid") or 0):
                        break
                except (OSError, ValueError, TypeError):
                    pass
                time.sleep(0.05)
            existing_pid = int(existing.get("pid") or 0)
            if existing_pid and pid_alive(existing_pid):
                raise SystemExit(
                    f"另一个 codata-web 正在运行（PID {existing_pid}），"
                    "请先停止旧实例"
                )
            lock_path.unlink(missing_ok=True)
    raise SystemExit("无法获取 codata-web 运行锁，请检查 data/.codata-web.lock")


def _release_web_lock(lock_path: Path) -> None:
    try:
        current = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        current = {}
    if int(current.get("pid") or 0) == os.getpid():
        lock_path.unlink(missing_ok=True)


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(prog="codata-web", description="Co-data React panel + API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    args, _ = parser.parse_known_args()
    lock_path = _acquire_web_lock(settings.output_dir)
    threading.Thread(
        target=start_email_worker,
        args=(settings,),
        daemon=True,
        name="codata-email-worker",
    ).start()
    try:
        uvicorn.run(
            "codata.api_server:app", host=args.host, port=args.port, reload=False
        )
    finally:
        _release_web_lock(lock_path)

__all__ = [name for name in globals() if not name.startswith("__")]
