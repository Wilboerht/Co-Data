from __future__ import annotations

import csv
import hashlib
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
from starlette.background import BackgroundTask
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from zoneinfo import ZoneInfo

from .api import DOUYIN_COST, XHS_COST, DataFlowAPI, RnoteAPI
from .auth import (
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
from .client import DataFlowClient, RnoteClient
from .config import PROJECT_ROOT, Settings, load_settings, runtime_env_path
from .cooperation_statuses import (
    COOPERATION_OPEN_CODES,
    COOPERATION_STATUS_CODES,
    COOPERATION_STATUS_DEFS,
    COOPERATION_STATUS_LABELS,
    normalize_cooperation_status,
)
from .db import (
    Database,
    JobBusyError,
    SCHEMA_VERSION,
    normalize_email_address,
)
from .diagnostics import config_warnings
from .email_crypto import (
    EmailKeyError,
    decrypt_secret,
    encrypt_secret,
    key_fingerprint,
)
from .email_sender import (
    EmailSendError,
    get_smtp_credential,
    test_smtp,
    validate_microsoft_oauth_account,
)
from .email_signature import compose_email_bodies, signature_logo_url
from .email_worker import start_email_worker
from .email_templates import (
    TEMPLATE_VARIABLES,
    VARIABLE_PATTERN,
    creator_context,
    render_template,
)
from .normalize import (
    as_optional_int,
    format_fans_wan,
    normalize_tier_label,
    split_tags,
)
from .platforms import PlatformConfigError, load_registry
from .providers import build_provider
from .panel.queries import EXPORT_COLUMNS, JOB_STATUS_LABELS, PLATFORM_LABELS, ROUND_STATUS_LABELS
from .panel.runner import start_round_job, terminate_job_process
from .lead_statuses import (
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
from .lead_identity import LeadIdentityMismatch, verify_lead_identity
from .leads import convert_lead
from .matching import match_lead_against_creators
from .statuses import STATUS_CODES, STATUS_DEFS, STATUS_LABELS, normalize_status
from .storage import unwrap_data

settings = load_settings(require_credentials=False)
ENV_PATH = runtime_env_path()
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
settings_update_lock = threading.Lock()
maintenance_logger = logging.getLogger("codata.maintenance")


def serialized_settings_update(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with settings_update_lock:
            return fn(*args, **kwargs)

    return wrapped

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/login",
    "/api/auth/me",
    "/api/email/unsubscribe",
}
_ROUND_NAMES_VISIBLE: ContextVar[bool] = ContextVar(
    "codata_round_names_visible", default=True
)


def _round_names_visible() -> bool:
    return True


def _set_round_names_visibility(user: dict[str, Any] | None) -> None:
    return None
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


class LocalOriginMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if (
            request.method not in SAFE_METHODS
            and request.url.path != "/api/email/unsubscribe"
        ):
            origin = request.headers.get("origin")
            if origin and origin not in settings.allowed_origins:
                return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)


class RequestSizeMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        raw = request.headers.get("content-length")
        if raw:
            try:
                limit = settings.max_request_bytes
                path = request.url.path
                if path.startswith("/api/cooperation-cases/") and path.endswith("/attachments"):
                    limit = settings.attachment_max_bytes + 1_000_000
                if int(raw) > limit:
                    return JSONResponse({"detail": "请求体过大"}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "无效的 Content-Length"}, status_code=400)
        elif request.method not in SAFE_METHODS and request.headers.get(
            "transfer-encoding"
        ):
            return JSONResponse(
                {"detail": "分块请求体不受支持，请提供 Content-Length"},
                status_code=411,
            )
        return await call_next(request)


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            not path.startswith("/api/")
            or path in PUBLIC_API_PATHS
            or (path == "/api/email/signature/logo" and request.method == "GET")
            or request.method == "OPTIONS"
        ):
            return await call_next(request)
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return JSONResponse({"detail": "请先登录"}, status_code=401)

        db = Database(settings.output_dir)
        request.state.auth_db = db
        try:
            session = await run_in_threadpool(
                db.get_session, hash_session_token(token)
            )
            if not session:
                return JSONResponse({"detail": "登录已失效，请重新登录"}, status_code=401)
            if request.method not in SAFE_METHODS:
                csrf = request.headers.get(CSRF_HEADER)
                if not csrf or not hmac.compare_digest(csrf, session["session"]["csrf_token"]):
                    return JSONResponse({"detail": "CSRF 校验失败"}, status_code=403)
            if (
                session["user"].get("must_change_password")
                and path not in {"/api/auth/change-password", "/api/auth/logout"}
            ):
                return JSONResponse({"detail": "请先修改初始密码"}, status_code=403)
            request.state.user = session["user"]
            request.state.session = session["session"]
            _set_round_names_visibility(session["user"])
            return await call_next(request)
        finally:
            db.close()


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if _secure_request(request):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: https:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; "
                "base-uri 'self'; form-action 'self'",
            )
        return response


app = FastAPI(
    title="Co-data API",
    version="0.2.0",
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(AuthMiddleware)
app.add_middleware(LocalOriginMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestSizeMiddleware)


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


def _maintenance_loop() -> None:
    while True:
        time.sleep(24 * 60 * 60)
        try:
            _run_maintenance()
        except Exception:
            maintenance_logger.exception("daily maintenance failed")


@app.on_event("startup")
def reconcile_jobs_on_startup() -> None:
    for warning in config_warnings(settings):
        print(f"[config] {warning}", file=sys.stderr)
    _run_maintenance()
    threading.Thread(
        target=_maintenance_loop, name="codata-maintenance", daemon=True
    ).start()


def get_db(request: Request) -> Generator[Database, None, None]:
    existing = getattr(request.state, "auth_db", None)
    if existing is not None:
        yield existing
        return
    db = Database(settings.output_dir)
    try:
        yield db
    finally:
        db.close()


def _csv(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


EXPORT_FIELDS = {
    "昵称": "nickname",
    "粉丝数": "fans",
    "粉丝数(万)": "fans_wan",
    "粉丝层级": "fans_tier",
    "数据轮次": "data_round",
    "采用状态": "status_label",
    "合作状态": "cooperation_status_label",
    "合作更新时间": "cooperation_updated_at",
    "匹配方向": "match_direction",
    "备注": "remark",
    "笔记数": "posted",
    "总点赞": "liked",
    "互动量": "interaction",
    "标签": "tags",
    "主页URL": "profile_url",
    "账号ID": "account_id",
    "代表作": "top_title",
    "命中关键词": "matched_keywords",
    "来源标签": "source",
    "平台": "platform_label",
    "负责人": "owner_username",
    "合作主平台": "cooperation_platform",
    "合作次数": "cooperation_count",
    "最近完成合作": "cooperation_last_completed_at",
    "原始标题": "raw_title",
    "样本笔记": "sample_notes",
    "样本点赞": "sample_likes",
    "样本互动": "sample_interactions",
}


def _safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


_SECRET_QUERY_RE = re.compile(
    r"([?&](?:token|api_?key|apikey|access_token|auth)=)[^&\s\"']+", re.IGNORECASE
)


def _public_error(exc: Any) -> str:
    text = str(exc or "")
    text = _SECRET_QUERY_RE.sub(r"\1***", text)
    text = re.sub(r"(https?://[^\s?#\"']+)\?[^\s\"']*", r"\1", text)
    return text[:300]


def _export_value(item: dict[str, Any], header: str) -> Any:
    key = EXPORT_FIELDS[header]
    value = item.get(key)
    if key in ("fans", "posted", "liked", "interaction") and value is None:
        value = ""
    return _safe_cell(value)


def _creator_export_columns(actor: dict[str, Any]) -> list[str]:
    return list(EXPORT_COLUMNS)


def _lead_export_columns(actor: dict[str, Any]) -> list[str]:
    return list(LEAD_EXPORT_COLUMNS)


def _iter_export_items(
    db: Database,
    round_id: int | None,
    filters: dict[str, Any],
    page_size: int = 500,
    sort: str = "fans",
    order: str = "desc",
) -> Generator[dict[str, Any], None, None]:
    with db._conn:
        db._conn.execute("BEGIN")
        page = 1
        while True:
            result = db.query_creators(
                round_id,
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
                include_count=False,
                **filters,
            )
            items = result["items"]
            for raw in items:
                yield _creator_dict(raw)
            if len(items) < page_size:
                break
            page += 1


def _json_list(value: Any) -> list[Any]:
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return []
    return loaded if isinstance(loaded, list) else []


PROVIDER_LABELS = {
    "auto": "自动",
    "cheapest": "自动（最便宜）",
    "default": "自动",
    "dataflow": "DataFlow",
    "rnote": "Rnote",
    "everyinfra": "EveryInfra",
    "tikhub": "TikHub",
    "justoneapi": "JustOneAPI",
    "socialdatax": "SocialDataX",
    "redfox": "RedFoxHub",
}


def _round_dict(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    platform = str(row.get("platform") or "xhs")
    provider = str(row.get("provider") or "dataflow")
    payload["status_label"] = ROUND_STATUS_LABELS.get(str(row.get("status")), str(row.get("status")))
    payload["platform"] = platform
    payload["platform_label"] = PLATFORM_LABELS.get(platform, platform)
    payload["provider"] = provider
    payload["provider_label"] = PROVIDER_LABELS.get(provider, provider)
    payload["archived"] = bool(row.get("archived_at"))
    if payload["archived"]:
        payload["status_label"] = "已归档"
    if not _round_names_visible():
        return {
            key: payload.get(key)
            for key in (
                "id",
                "name",
                "status",
                "status_label",
                "created_at",
                "started_at",
                "finished_at",
                "archived_at",
                "archived",
            )
        } | {"name": ""}
    return payload


def _job_dict(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    payload = dict(job)
    payload.pop("pid", None)
    payload["status_label"] = JOB_STATUS_LABELS.get(str(job.get("status")), str(job.get("status")))
    return payload


def _round_payload(db: Database, round_id: int) -> dict[str, Any]:
    row = db.get_round(round_id)
    if not row:
        raise HTTPException(404, "轮次不存在")
    keywords = db.get_round_keywords(round_id, include_disabled=True)
    payload = _round_dict(row)
    payload["keywords"] = "、".join(item["word"] for item in keywords)
    payload["keyword_details"] = keywords
    payload["summary"] = db.round_summary(round_id)
    payload["job"] = _job_dict(db.latest_job(round_id))
    if not _round_names_visible():
        payload["keywords"] = ""
        payload["keyword_details"] = []
        payload["summary"] = {}
        payload["job"] = None
    return payload


def _cooperation_label(value: Any) -> str:
    code = normalize_cooperation_status(value, default="")
    if not code:
        return "未进入"
    return COOPERATION_STATUS_LABELS.get(code, code)


COOPERATION_ATTACHMENT_CATEGORIES = {
    "contract": "合同/协议",
    "quote": "报价/沟通",
    "screenshot": "截图",
    "settlement": "结算凭证",
    "other": "其他",
}


def _case_dict(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    status = normalize_cooperation_status(payload.get("status"), default="")
    payload["status"] = status
    payload["status_label"] = COOPERATION_STATUS_LABELS.get(status, status)
    payload["active"] = status in COOPERATION_OPEN_CODES
    return payload


def _case_event_dict(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    payload["from_status_label"] = _cooperation_label(
        payload.get("status_from") or ""
    )
    payload["to_status_label"] = _cooperation_label(payload.get("status_to") or "")
    return payload


def _attachment_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "case_id": int(row["case_id"]),
        "event_id": row.get("event_id"),
        "original_name": row.get("original_name") or "",
        "content_type": row.get("content_type") or "",
        "size_bytes": int(row.get("size_bytes") or 0),
        "sha256": row.get("sha256") or "",
        "category": row.get("category") or "other",
        "category_label": COOPERATION_ATTACHMENT_CATEGORIES.get(
            row.get("category") or "other", "其他"
        ),
        "description": row.get("description") or "",
        "uploaded_by": row.get("uploaded_by"),
        "uploaded_by_username": row.get("uploaded_by_username") or "",
        "created_at": row.get("created_at") or "",
        "download_url": f"/api/cooperation-attachments/{int(row['id'])}",
    }


def _work_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "case_id": int(row["case_id"]),
        "platform": row.get("platform") or "",
        "url": row.get("url") or "",
        "title": row.get("title") or "",
        "published_at": row.get("published_at") or "",
        "note": row.get("note") or "",
        "created_by": row.get("created_by"),
        "created_by_username": row.get("created_by_username") or "",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
    }


def _cooperation_case_payload(db: Database, case_id: int) -> dict[str, Any]:
    detail = db.cooperation_case_detail(int(case_id))
    if not detail:
        raise HTTPException(404, "合作记录不存在")
    case = _case_dict(detail["case"])
    case["summary_info"] = detail["summary"]
    creator_platform = case["platform"]
    creator_user_id = case["user_id"]
    creator = db.get_creator(creator_platform, creator_user_id) or {}
    case["creator"] = {
        "platform": creator_platform,
        "user_id": creator_user_id,
        "nickname": creator.get("nickname") or "",
        "avatar": creator.get("avatar") or "",
        "follow_up_user_id": creator.get("follow_up_user_id"),
    }
    return {
        "case": case,
        "summary": detail["summary"],
        "events": [_case_event_dict(item) for item in detail["events"]],
        "attachments": [
            _attachment_dict(item) for item in detail["attachments"]
        ],
        "works": [_work_dict(item) for item in detail["works"]],
    }


def _validate_work_payload(work: Any) -> dict[str, Any]:
    if not isinstance(work, dict):
        raise HTTPException(400, "作品数据格式错误")
    url = str(work.get("url") or "").strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(400, "作品链接必须是 http/https 地址")
    if len(url) > 2000:
        raise HTTPException(400, "作品链接过长")
    title = str(work.get("title") or "").strip()
    note = str(work.get("note") or "").strip()
    if len(title) > 500 or len(note) > 2000:
        raise HTTPException(400, "作品标题或备注过长")
    return {
        "platform": str(work.get("platform") or "").strip()[:40],
        "url": url,
        "title": title,
        "published_at": str(work.get("published_at") or "").strip()[:40] or None,
        "note": note,
    }


def _attachment_root() -> Path:
    return settings.output_dir / "cooperation_attachments"


def _case_actor(request: Request) -> dict[str, Any]:
    return require_user(request)


def _case_error(exc: ValueError, *, conflict: bool = True) -> HTTPException:
    message = str(exc)
    return HTTPException(409 if conflict else 400, message)


def _creator_dict(row: dict[str, Any]) -> dict[str, Any]:
    auto_tags = [str(tag) for tag in _json_list(row.get("auto_tags"))]
    manual_tags = split_tags(row.get("tags_manual"))
    tags = list(dict.fromkeys([*auto_tags, *manual_tags]))
    source_keywords = [str(item) for item in _json_list(row.get("source_keywords"))]
    source_labels = [str(item) for item in _json_list(row.get("source_labels"))]
    fans = row.get("fans")
    user_id = row["user_id"]
    account_id = row.get("account_id")
    if account_id is None:
        account_id = "" if str(user_id).startswith("import:") else user_id
    tier_label = normalize_tier_label(fans, row.get("tier_label")) or "—"
    data_round = row.get("data_round") or row.get("round_name") or ""
    row_status = normalize_status(row.get("status"))
    cooperation_status = normalize_cooperation_status(
        row.get("cooperation_status"), default=""
    )
    payload = {
        "key": f"{row['platform']}|{row['user_id']}",
        "round_id": row.get("round_id"),
        "platform": row["platform"],
        "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
        "user_id": row["user_id"],
        "account_id": account_id,
        "nickname": row.get("nickname") or "(未补全)",
        "avatar": row.get("avatar") or "",
        "fans": fans,
        "follows": row.get("follows"),
        "collected": row.get("collected"),
        "fans_wan": format_fans_wan(fans) if fans is not None else "—",
        "fans_tier": tier_label,
        "round_name": row.get("round_name") or "",
        "data_round": data_round,
        "status": row_status,
        "status_label": STATUS_LABELS.get(row_status, row_status),
        "round_status": normalize_status(row.get("round_status") or row.get("status")),
        "round_status_label": STATUS_LABELS.get(
            normalize_status(row.get("round_status") or row.get("status")),
            normalize_status(row.get("round_status") or row.get("status")),
        ),
        "cooperation_status": cooperation_status,
        "cooperation_status_label": (
            _cooperation_label(cooperation_status) if cooperation_status else ""
        ),
        "cooperation_updated_at": row.get("cooperation_updated_at") or "",
        "cooperation_count": int(row.get("cooperation_count") or 0),
        "cooperation_last_completed_at": row.get("cooperation_last_completed_at") or "",
        "cooperation_case_id": row.get("cooperation_case_id"),
        "updated_at": row.get("updated_at") or "",
        "enrichment_status": row.get("enrichment_status") or "not_fetched",
        "match_direction": row.get("match_direction") or "",
        "posted": row.get("posted"),
        "liked": row.get("liked"),
        "interaction": row.get("interaction"),
        "tags": "、".join(tags),
        "auto_tags": auto_tags,
        "tags_manual": row.get("tags_manual") or "",
        "profile_url": row.get("profile_url") or "",
        "red_id": row.get("red_id") or "",
        "top_title": row.get("top_title") or "",
        "top_url": row.get("top_url") or "",
        "top_liked": row.get("top_liked"),
        "source_keywords": source_keywords,
        "source_labels": source_labels,
        "matched_keywords": "、".join(source_keywords),
        "source": "、".join(source_labels),
        "remark": row.get("remark") or "",
        "owner_user_id": (
            row.get("follow_up_user_id")
            if row.get("follow_up_user_id") is not None
            else row.get("owner_user_id")
        ),
        "owner_username": row.get("owner_username") or "",
        "claimed_at": row.get("followed_at") or row.get("claimed_at"),
        "cooperation_platform": row.get("cooperation_platform") or "",
        "raw_title": row.get("raw_title") or "",
        "sample_notes": row.get("sample_notes") or 0,
        "sample_likes": row.get("sample_likes") or 0,
        "sample_collected": row.get("sample_collected") or 0,
        "sample_comments": row.get("sample_comments") or 0,
        "sample_interactions": row.get("sample_interactions") or 0,
        "ip_location": row.get("ip_location") or "",
        "verify_info": row.get("verify_info") or "",
        "fetched_at": row.get("fetched_at") or "",
    }
    if not _round_names_visible():
        payload["round_name"] = ""
        payload["data_round"] = ""
    return payload


def _queue_item(row: dict[str, Any]) -> dict[str, Any]:
    status = normalize_status(row.get("status"))
    payload = {
        "key": f"{row['platform']}|{row['user_id']}",
        "round_id": int(row["round_id"]),
        "round_name": row.get("round_name") or "",
        "platform": row["platform"],
        "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
        "user_id": row["user_id"],
        "nickname": row.get("nickname") or "(未补全)",
        "avatar": row.get("avatar") or "",
        "fans": row.get("fans"),
        "fans_wan": format_fans_wan(row.get("fans")) if row.get("fans") is not None else "—",
        "interaction": row.get("interaction"),
        "tier": row.get("derived_tier") or "—",
        "sample_notes": int(row.get("sample_notes") or 0),
        "sample_interactions": int(row.get("sample_interactions") or 0),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "owner_user_id": row.get("owner_user_id"),
        "owner_username": row.get("owner_username") or "",
        "match_direction": row.get("match_direction") or "",
        "source_keywords": [str(item) for item in _json_list(row.get("source_keywords"))],
        "updated_at": row.get("updated_at") or "",
    }
    if not _round_names_visible():
        payload["round_name"] = ""
    return payload


def _efficiency_item(row: dict[str, Any]) -> dict[str, Any]:
    platform = str(row.get("platform") or "xhs")
    status = str(row.get("status") or "")
    payload = {
        **row,
        "platform_label": PLATFORM_LABELS.get(platform, platform),
        "status_label": ROUND_STATUS_LABELS.get(status, status),
    }
    if not _round_names_visible():
        payload["name"] = ""
        payload.pop("cost", None)
    return payload


def _lead_dict(row: dict[str, Any]) -> dict[str, Any]:
    status = normalize_lead_status(row.get("status"))
    payload = {
        "id": int(row["id"]),
        "platform": row.get("platform") or "xhs",
        "platform_label": PLATFORM_LABELS.get(row.get("platform") or "xhs", row.get("platform") or "xhs"),
        "nickname": row.get("nickname") or "",
        "account_id": row.get("account_id") or "",
        "platform_handle": row.get("platform_handle") or "",
        "identity_status": row.get("identity_status") or "unverified",
        "identity_status_label": LEAD_IDENTITY_LABELS.get(
            row.get("identity_status") or "unverified",
            row.get("identity_status") or "unverified",
        ),
        "identity_confidence": row.get("identity_confidence") or "",
        "identity_provider": row.get("identity_provider") or "",
        "identity_checked_at": row.get("identity_checked_at"),
        "identity_note": row.get("identity_note") or "",
        "profile_url": row.get("profile_url") or "",
        "raw_title": row.get("raw_title") or "",
        "source": row.get("source") or "",
        "source_label": LEAD_SOURCE_LABELS.get(row.get("source") or "", row.get("source") or ""),
        "source_round_id": row.get("source_round_id"),
        "source_round_name": row.get("source_round_name") or "",
        "owner_user_id": row.get("owner_user_id"),
        "owner_username": row.get("owner_username") or "",
        "status": status,
        "status_label": LEAD_STATUS_LABELS.get(status, status),
        "legacy_user_id": row.get("legacy_user_id") or "",
        "created_by": row.get("created_by"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "converted_platform": row.get("converted_platform") or "",
        "converted_user_id": row.get("converted_user_id") or "",
        "converted_at": row.get("converted_at"),
        "matched_platform": row.get("matched_platform") or "",
        "matched_user_id": row.get("matched_user_id") or "",
        "matched_round_id": row.get("matched_round_id"),
        "matched_round_name": row.get("matched_round_name") or "",
        "matched_at": row.get("matched_at"),
        "match_confidence": row.get("match_confidence") or "",
    }
    if not _round_names_visible():
        payload["source_round_name"] = ""
        payload["matched_round_name"] = ""
        if payload["match_confidence"] == "round_account_id":
            payload["match_confidence"] = "auto"
        if payload["identity_confidence"] == "round_account_id":
            payload["identity_confidence"] = "auto"
    return payload


def _lead_detail(db: Database, lead_id: int) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    payload = _lead_dict(lead)
    payload["raw_json"] = _safe_json_object(lead.get("raw_json"))
    rounds = db.lead_rounds(lead_id)
    attempts = db.lead_attempts(lead_id)
    identity_events = db.lead_identity_events(lead_id)
    if not _round_names_visible():
        for item in rounds:
            item["round_name"] = ""
            if "data_round" in item:
                item["data_round"] = ""
        for item in (*attempts, *identity_events):
            if item.get("confidence") == "round_account_id":
                item["confidence"] = "auto"
    payload["rounds"] = rounds
    payload["attempts"] = attempts
    payload["identity_events"] = identity_events
    matched_platform = str(lead.get("matched_platform") or "")
    matched_user_id = str(lead.get("matched_user_id") or "")
    if matched_platform and matched_user_id:
        creator = db.get_creator(matched_platform, matched_user_id)
        payload["matched_creator"] = (
            {
                "platform": matched_platform,
                "user_id": matched_user_id,
                "nickname": (creator or {}).get("nickname") or "",
                "avatar": (creator or {}).get("avatar") or "",
                "fans": (creator or {}).get("fans"),
                "profile_url": (creator or {}).get("profile_url") or "",
            }
            if creator
            else None
        )
    else:
        payload["matched_creator"] = None
    return payload


def _checked_raw_json(value: Any) -> Any:
    if value is None:
        return {}
    text = json.dumps(value, ensure_ascii=False)
    if len(text.encode("utf-8")) > 100_000:
        raise HTTPException(400, "原始数据字段过大")
    return value


def _lead_identifiable(
    nickname: Any, account_id: Any, platform_handle: Any, profile_url: Any
) -> bool:
    return any(
        str(value or "").strip()
        for value in (nickname, account_id, platform_handle, profile_url)
    )


def _validate_owner(db: Database, owner_user_id: int | None) -> None:
    if owner_user_id is None:
        return
    user = db.get_user(int(owner_user_id))
    if not user or user.get("disabled"):
        raise HTTPException(400, "负责人不存在或已禁用")
    if user.get("role") != "admin" and not user.get("can_edit_leads"):
        raise HTTPException(400, "负责人必须拥有线索权限")


def _ensure_lead_owner(
    lead: dict[str, Any], actor: dict[str, Any], action: str = "处理"
) -> None:
    if actor.get("role") == "admin":
        return
    owner = lead.get("owner_user_id")
    if owner is not None and int(owner) != int(actor["id"]):
        raise HTTPException(403, f"只能{action}自己负责的线索")


def _check_owner_change(actor: dict[str, Any], owner_user_id: int | None) -> None:
    if actor.get("role") != "admin" and owner_user_id not in (None, actor["id"]):
        raise HTTPException(403, "只能将线索分配给自己")


def _validate_lead_status(value: str | None) -> str | None:
    if value is None:
        return None
    code = normalize_lead_status(value, default="")
    if code not in LEAD_STATUS_CODES:
        raise HTTPException(400, "无效的线索状态")
    return code


def _detail_payload(db: Database, round_id: int, platform: str, user_id: str) -> dict[str, Any]:
    rows = db.creator_table(round_id, platform=platform, user_id=user_id)
    row = rows[0] if rows else None
    if not row:
        raise HTTPException(404, "达人不存在")
    detail = db.creator_detail(round_id, platform, user_id)
    if not detail:
        raise HTTPException(404, "达人详情不存在")
    payload = _creator_dict(row)
    payload.update(
        {
            "desc": detail.get("desc") or "",
            "creator_tags": _json_list(detail.get("tags_json")),
            "raw_json": _safe_json_object(detail.get("raw_json")),
            "cooperation_cases": [
                {
                    **item,
                    "status_label": _cooperation_label(item.get("status")),
                }
                for item in db.cooperation_cases(platform, user_id)
            ],
            "cooperation_summary": db.cooperation_summary(platform, user_id),
            "cooperation_history": db.cooperation_history(platform, user_id, 20),
            "notes": [
                {
                    "note_id": note.get("note_id"),
                    "title": note.get("title") or "",
                    "type": note.get("type") or "",
                    "published_at": note.get("published_at"),
                    "liked": note.get("liked") or 0,
                    "collected": note.get("collected") or 0,
                    "comments": note.get("comments") or 0,
                    "shares": note.get("shares") or 0,
                    "url": note.get("url") or "",
                    "keywords": note.get("keywords") or [],
                }
                for note in detail.get("notes") or []
            ],
        }
    )
    return payload


def _safe_json_object(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _validated_status(value: str | None) -> str | None:
    if value is None:
        return None
    code = normalize_status(value, default="")
    if code not in STATUS_CODES:
        raise HTTPException(400, "无效的采用状态")
    return code


def _validated_cooperation_status(
    value: str | None, *, allow_empty: bool = False
) -> str | None:
    if value is None:
        return None
    if not str(value).strip():
        if allow_empty:
            return ""
        raise HTTPException(400, "无效的合作状态")
    code = normalize_cooperation_status(value, default="")
    if code not in COOPERATION_STATUS_CODES:
        raise HTTPException(400, "无效的合作状态")
    return code


KeywordText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class UpdateCreatorRequest(BaseModel):
    status: str | None = Field(None, max_length=40)
    cooperation_status: str | None = Field(None, max_length=40)
    match_direction: str | None = Field(None, max_length=100)
    tags_manual: str | None = Field(None, max_length=500)
    remark: str | None = Field(None, max_length=2000)
    expected_updated_at: str | None = Field(None, max_length=40)
    expected_status: str | None = Field(None, max_length=40)
    expected_cooperation_status: str | None = Field(None, max_length=40)
    expected_cooperation_updated_at: str | None = Field(None, max_length=40)


class BatchItem(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=100)
    expected_updated_at: str | None = Field(None, max_length=40)
    expected_status: str | None = Field(None, max_length=40)
    expected_cooperation_status: str | None = Field(None, max_length=40)
    expected_cooperation_updated_at: str | None = Field(None, max_length=40)


class BatchUpdateRequest(UpdateCreatorRequest):
    items: list[BatchItem] = Field(max_length=500)
    set_owner: bool = False
    owner_user_id: int | None = None


class BatchClaimRequest(BaseModel):
    items: list[BatchItem] = Field(min_length=1, max_length=500)


class CooperationUpdateRequest(BaseModel):
    status: str = Field(max_length=40)
    expected_status: str | None = Field(None, max_length=40)
    expected_updated_at: str | None = Field(None, max_length=40)


class CooperationBatchItem(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=100)
    expected_status: str | None = Field(None, max_length=40)
    expected_updated_at: str | None = Field(None, max_length=40)


class CooperationBatchRequest(BaseModel):
    status: str = Field(max_length=40)
    items: list[CooperationBatchItem] = Field(min_length=1, max_length=500)


class CooperationCaseCreateRequest(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=100)
    status: str | None = Field(None, max_length=40)
    note: str | None = Field(None, max_length=5000)


class CooperationCaseStatusRequest(BaseModel):
    status: str = Field(min_length=1, max_length=40)
    note: str | None = Field(None, max_length=5000)
    expected_updated_at: str | None = Field(None, max_length=60)


class CooperationCaseSummaryRequest(BaseModel):
    summary: str = Field("", max_length=5000)
    expected_updated_at: str | None = Field(None, max_length=60)


class CooperationCaseNoteRequest(BaseModel):
    note: str = Field(min_length=1, max_length=5000)


class CooperationWorkRequest(BaseModel):
    platform: str = Field("", max_length=40)
    url: str = Field(min_length=1, max_length=2000)
    title: str = Field("", max_length=500)
    published_at: str = Field("", max_length=40)
    note: str = Field("", max_length=2000)


class CooperationCompleteRequest(BaseModel):
    note: str | None = Field(None, max_length=5000)
    expected_updated_at: str | None = Field(None, max_length=60)
    works: list[CooperationWorkRequest] = Field(default_factory=list, max_length=50)


class CooperationCorrectionRequest(BaseModel):
    status: str = Field(min_length=1, max_length=40)
    note: str = Field(min_length=1, max_length=5000)


class LeadCreateRequest(BaseModel):
    platform: str = Field("xhs", min_length=1, max_length=20)
    nickname: str = Field("", max_length=200)
    account_id: str = Field("", max_length=200)
    platform_handle: str = Field("", max_length=200)
    profile_url: str = Field("", max_length=2000)
    raw_title: str = Field("", max_length=500)
    source: str = Field("manual", max_length=30)
    source_round_id: int | None = None
    owner_user_id: int | None = None
    raw_json: dict[str, Any] | None = None


class LeadUpdateRequest(BaseModel):
    platform: str | None = Field(None, min_length=1, max_length=20)
    nickname: str | None = Field(None, max_length=200)
    account_id: str | None = Field(None, max_length=200)
    platform_handle: str | None = Field(None, max_length=200)
    profile_url: str | None = Field(None, max_length=2000)
    raw_title: str | None = Field(None, max_length=500)
    source: str | None = Field(None, max_length=30)
    source_round_id: int | None = None
    owner_user_id: int | None = None
    status: str | None = Field(None, max_length=30)


class LeadVerifyRequest(BaseModel):
    provider: str = Field("auto", min_length=1, max_length=20)
    account_id: str | None = Field(None, max_length=200)
    platform_handle: str | None = Field(None, max_length=200)
    profile_url: str | None = Field(None, max_length=2000)
    apply: bool = False
    confirm_mismatch: bool = False


class LeadBulkRequest(BaseModel):
    items: list[LeadCreateRequest] = Field(min_length=1, max_length=500)


class LeadAssignRequest(BaseModel):
    owner_user_id: int | None = None


class CreatorAssignRequest(BaseModel):
    owner_user_id: int | None = None


class LeadConvertRequest(BaseModel):
    account_id: str = Field("", max_length=200)
    platform_handle: str = Field("", max_length=200)
    profile_url: str = Field("", max_length=2000)
    fetch: bool = True
    provider: str = Field("auto", min_length=1, max_length=20)
    confirm_mismatch: bool = False


class CreateRoundRequest(BaseModel):
    keywords: list[KeywordText] = Field(min_length=1, max_length=50)
    category: str | None = Field(None, max_length=40)
    pages: int = Field(1, ge=1, le=20)
    max_creators: int | None = Field(20, ge=0, le=500)
    name: str | None = Field(None, max_length=100)
    platform: str = Field("xhs", min_length=1, max_length=20)
    provider: str = Field("auto", min_length=1, max_length=20)
    refresh_users: bool = False
    start: bool = True


class RunRoundRequest(BaseModel):
    refresh_users: bool = False
    force: bool = False
    provider: str | None = Field(None, min_length=1, max_length=20)


class PurgeRoundRequest(BaseModel):
    confirm_name: str = Field(min_length=1, max_length=100)


class DeleteCooperationCaseRequest(BaseModel):
    confirm: bool = False


class KeywordCreateRequest(BaseModel):
    word: KeywordText
    category: str | None = Field(None, max_length=40)
    enabled: bool = True


class KeywordUpdateRequest(BaseModel):
    category: str | None = Field(None, max_length=40)
    enabled: bool | None = None


class DataflowTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4000)
    verify: bool = True


class RnoteTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4000)
    verify: bool = True


class ProviderTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4000)
    verify: bool = True


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=1, max_length=200)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)
    role: str = Field(default="member", max_length=20)
    can_collect: bool = False
    can_edit_leads: bool = False
    can_send_email: bool = False


class UserUpdateRequest(BaseModel):
    role: str | None = Field(None, max_length=20)
    disabled: bool | None = None
    can_collect: bool | None = None
    can_edit_leads: bool | None = None
    can_send_email: bool | None = None


class UserResetPasswordRequest(BaseModel):
    new_password: str = Field(min_length=1, max_length=200)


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


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else ""
    if peer in settings.trusted_proxies:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded[:64]
    return peer[:64]


def _secure_request(request: Request) -> bool:
    peer = request.client.host if request.client else ""
    proto = ""
    if peer in settings.trusted_proxies:
        proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return settings.cookie_secure or request.url.scheme == "https" or proto == "https"


def require_admin(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user or user.get("role") != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def require_collector(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user or (user.get("role") != "admin" and not user.get("can_collect")):
        raise HTTPException(403, "当前账号没有发起采集的权限，请联系管理员")
    return user


def require_lead_editor(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user or (
        user.get("role") != "admin" and not user.get("can_edit_leads")
    ):
        raise HTTPException(403, "当前账号没有维护线索的权限，请联系管理员")
    return user


def require_lead_converter(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "请先登录")
    if user.get("role") == "admin":
        return user
    if not user.get("can_collect"):
        raise HTTPException(403, "当前账号没有发起采集的权限，请联系管理员")
    if not user.get("can_edit_leads"):
        raise HTTPException(403, "当前账号没有维护线索的权限，请联系管理员")
    return user


def require_user(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "请先登录")
    return user


def require_email_sender(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "请先登录")
    if user.get("role") != "admin" and not user.get("can_send_email"):
        raise HTTPException(403, "当前账号没有自动发件权限，请联系管理员")
    return user


def _set_session_cookie(response: Response, token: str, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _clear_session_cookie(response: Response, secure: bool) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


@app.get("/api/health")
def health() -> dict[str, Any]:
    path = settings.output_dir / "codata.sqlite"
    if not path.exists():
        raise HTTPException(503, "数据库不可用")
    try:
        conn = sqlite3.connect(path, timeout=3)
        try:
            conn.execute("SELECT 1").fetchone()
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except Exception as exc:
        raise HTTPException(503, "数据库不可用") from exc
    if version != SCHEMA_VERSION:
        raise HTTPException(503, "数据库 schema 版本与应用不兼容")
    return {"ok": True, "database": "ok", "schema_version": version}


@app.post("/api/auth/login")
def auth_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    username = normalize_username(payload.username)
    ip = _client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    keys = [f"ip:{ip}", f"user:{username}:{ip}"]
    blocked = [key for key in keys if login_limiter.blocked(key)]
    if blocked:
        retry = max(login_limiter.retry_after(key) for key in blocked)
        raise HTTPException(
            429,
            "登录尝试过多，请稍后再试",
            headers={"Retry-After": str(retry or 1)},
        )

    user = db.get_user_by_username(username)
    if not user:
        verify_dummy_password(payload.password)
    valid = bool(
        user
        and not user.get("disabled")
        and user.get("auth_source") == "password"
        and verify_password(payload.password, user.get("password_hash"))
    )
    if not valid:
        for key in keys:
            login_limiter.fail(key)
        db.audit(
            None,
            "auth.login_failed",
            username,
            ip,
            user_agent,
            {"reason": "invalid_credentials"},
        )
        raise HTTPException(401, "用户名或密码错误")

    for key in keys:
        login_limiter.reset(key)
    token = new_session_token()
    csrf_token = new_csrf_token()
    db.create_session(
        user["id"],
        hash_session_token(token),
        csrf_token,
        session_expiry(settings.session_days),
        ip,
        user_agent,
    )
    db.update_last_login(user["id"])
    db.audit(user["id"], "auth.login", username, ip, user_agent)
    _set_session_cookie(response, token, _secure_request(request))
    return {"user": _public_user(db.get_user(user["id"]) or user), "csrf_token": csrf_token}


@app.get("/api/auth/me")
def auth_me(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return {"user": None, "csrf_token": ""}
    session = db.get_session(hash_session_token(token))
    if not session:
        return {"user": None, "csrf_token": ""}
    return {
        "user": _public_user(session["user"]),
        "csrf_token": session["session"]["csrf_token"],
    }


@app.post("/api/auth/logout")
def auth_logout(
    request: Request,
    response: Response,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    session = getattr(request.state, "session", None)
    user = getattr(request.state, "user", None)
    if session:
        db.delete_session(session["token_hash"])
    if user:
        db.audit(user["id"], "auth.logout", user["username"], _client_ip(request), request.headers.get("user-agent", ""))
    _clear_session_cookie(response, _secure_request(request))
    return {"ok": True}


@app.post("/api/auth/change-password")
def auth_change_password(
    payload: ChangePasswordRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    current_user = getattr(request.state, "user", None)
    if not current_user:
        raise HTTPException(401, "请先登录")
    user = db.get_user(current_user["id"])
    if not user or not verify_password(payload.current_password, user.get("password_hash")):
        raise HTTPException(400, "当前密码不正确")
    if payload.new_password == payload.current_password:
        raise HTTPException(400, "新密码不能与当前密码相同")
    try:
        new_hash = hash_password(validate_password(payload.new_password))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    current_session = getattr(request.state, "session", None)
    db.update_user(user["id"], password_hash=new_hash, must_change_password=False)
    db.delete_user_sessions(
        user["id"],
        except_token_hash=current_session["token_hash"] if current_session else None,
    )
    db.audit(user["id"], "auth.password_changed", user["username"], _client_ip(request), request.headers.get("user-agent", ""))
    return {"ok": True}


@app.get("/api/users")
def list_users(
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    return [_public_user(user) for user in db.list_users()]


@app.post("/api/users")
def create_user(
    payload: UserCreateRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    role = (payload.role or "member").strip().lower()
    if role not in ROLES:
        raise HTTPException(400, "无效的角色")
    try:
        username = validate_username(payload.username)
        password_hash = hash_password(validate_password(payload.password))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        user_id = db.create_user(
            username,
            password_hash,
            role=role,
            can_collect=bool(payload.can_collect),
            can_edit_leads=bool(payload.can_edit_leads),
            can_send_email=bool(payload.can_send_email),
            must_change_password=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "user.created",
        username,
        _client_ip(request),
        request.headers.get("user-agent", ""),
        {
            "role": role,
            "can_collect": bool(payload.can_collect),
            "can_edit_leads": bool(payload.can_edit_leads),
            "can_send_email": bool(payload.can_send_email),
        },
    )
    return _public_user(db.get_user(user_id) or {})


@app.patch("/api/users/{user_id}")
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    target = db.get_user(user_id)
    if not target:
        raise HTTPException(404, "用户不存在")
    role = payload.role.strip().lower() if payload.role is not None else None
    if role is not None and role not in ROLES:
        raise HTTPException(400, "无效的角色")
    if target["id"] == admin["id"]:
        if payload.disabled:
            raise HTTPException(400, "不能停用自己的账号")
        if role is not None and role != target["role"]:
            raise HTTPException(400, "不能修改自己的角色，请由其他管理员操作")
    changes: dict[str, dict[str, Any]] = {}
    if role is not None and role != target["role"]:
        changes["role"] = {"from": target["role"], "to": role}
    if payload.disabled is not None and bool(payload.disabled) != bool(target["disabled"]):
        changes["disabled"] = {
            "from": bool(target["disabled"]),
            "to": bool(payload.disabled),
        }
    if payload.can_collect is not None and bool(payload.can_collect) != bool(
        target["can_collect"]
    ):
        changes["can_collect"] = {
            "from": bool(target["can_collect"]),
            "to": bool(payload.can_collect),
        }
    if payload.can_edit_leads is not None and bool(payload.can_edit_leads) != bool(
        target["can_edit_leads"]
    ):
        changes["can_edit_leads"] = {
            "from": bool(target["can_edit_leads"]),
            "to": bool(payload.can_edit_leads),
        }
    if payload.can_send_email is not None and bool(payload.can_send_email) != bool(
        target.get("can_send_email")
    ):
        changes["can_send_email"] = {
            "from": bool(target.get("can_send_email")),
            "to": bool(payload.can_send_email),
        }
    if not changes:
        return _public_user(target)
    try:
        db.update_user_with_admin_guard(
            target["id"],
            role=role,
            disabled=payload.disabled,
            can_collect=payload.can_collect,
            can_edit_leads=payload.can_edit_leads,
            can_send_email=payload.can_send_email,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if changes.get("disabled", {}).get("to") or "role" in changes:
        db.delete_user_sessions(target["id"])
    db.audit(
        admin["id"],
        "user.updated",
        target["username"],
        _client_ip(request),
        request.headers.get("user-agent", ""),
        {"changes": changes},
    )
    return _public_user(db.get_user(target["id"]) or target)


@app.post("/api/users/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    payload: UserResetPasswordRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    target = db.get_user(user_id)
    if not target:
        raise HTTPException(404, "用户不存在")
    if target["id"] == admin["id"]:
        raise HTTPException(400, "请通过右上角“修改密码”修改自己的密码")
    try:
        password_hash = hash_password(validate_password(payload.new_password))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.update_user(
        target["id"],
        password_hash=password_hash,
        must_change_password=True,
    )
    db.delete_user_sessions(target["id"])
    db.audit(
        admin["id"],
        "user.password_reset",
        target["username"],
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return {"ok": True}


@app.post("/api/users/{user_id}/revoke-sessions")
def revoke_user_sessions(
    user_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    target = db.get_user(user_id)
    if not target:
        raise HTTPException(404, "用户不存在")
    kept_current = target["id"] == admin["id"]
    current_session = getattr(request.state, "session", None)
    except_token_hash = (
        current_session.get("token_hash") if kept_current and current_session else None
    )
    revoked = db.delete_user_sessions(
        target["id"], except_token_hash=except_token_hash
    )
    db.audit(
        admin["id"],
        "user.sessions_revoked",
        target["username"],
        _client_ip(request),
        request.headers.get("user-agent", ""),
        {"revoked": revoked, "kept_current": kept_current},
    )
    return {"ok": True, "revoked": revoked, "kept_current": kept_current}


@app.get("/api/meta")
def api_meta() -> dict[str, Any]:
    return {
        "statuses": STATUS_DEFS,
        "default_status": "pending",
        "cooperation_statuses": COOPERATION_STATUS_DEFS,
        "cooperation_attachment_categories": [
            {"code": code, "label": label}
            for code, label in COOPERATION_ATTACHMENT_CATEGORIES.items()
        ],
        "lead_statuses": LEAD_STATUS_DEFS,
        "lead_identity_statuses": LEAD_IDENTITY_DEFS,
        "lead_sources": [
            {"code": code, "label": LEAD_SOURCE_LABELS[code]} for code in LEAD_SOURCE_CODES
        ],
        "platforms": [
            {"code": code, "label": label} for code, label in PLATFORM_LABELS.items()
        ],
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
        platforms_payload = registry.public_platforms()
        providers_payload = registry.public_providers()
        option = registry.cheapest("xhs")
        credentials_ok = bool(option)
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
    }


@app.get("/api/settings")
def api_settings(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not _round_names_visible():
        return {
            "host": "",
            "token_configured": False,
            "rnote_host": "",
            "rnote_token_configured": False,
            "output_dir": "",
            "cache_days": 0,
            "xhs_cost": 0,
            "douyin_cost": 0,
            "token_cny": 0,
            "usd_cny": 0,
            "credentials_ok": False,
            "providers": [],
            "platforms": [],
            "default_provider": None,
            "email_public_url": settings.public_url,
        }
    return _settings_payload(include_paths=bool(user and user.get("role") == "admin"))



class EmailAccountCreateRequest(BaseModel):
    scope: str = Field(default="personal", max_length=20)
    label: str = Field(default="", max_length=80)
    from_name: str = Field(default="", max_length=80)
    from_email: str = Field(min_length=3, max_length=254)
    reply_to: str = Field(default="", max_length=254)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    security: str = Field(default="starttls", max_length=20)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)
    auth_method: str = Field(default="password", max_length=30)
    oauth_tenant_id: str = Field(default="", max_length=100)
    oauth_client_id: str = Field(default="", max_length=100)
    daily_limit: int = Field(default=20, ge=0, le=500)
    min_interval_seconds: int = Field(default=60, ge=1, le=3600)
    template_subject: str = Field(default="", max_length=200)
    template_body: str = Field(default="", max_length=20000)
    sender_title: str = Field(default="", max_length=80)
    sender_wechat: str = Field(default="", max_length=80)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    window_start: str = Field(default="09:00", max_length=5)
    window_end: str = Field(default="18:00", max_length=5)
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5])
    jitter_seconds: int = Field(default=30, ge=0, le=600)
    auto_mark_contacted: bool = False


class EmailAccountUpdateRequest(BaseModel):
    label: str | None = Field(None, max_length=80)
    from_name: str | None = Field(None, max_length=80)
    from_email: str | None = Field(None, max_length=254)
    reply_to: str | None = Field(None, max_length=254)
    host: str | None = Field(None, max_length=253)
    port: int | None = Field(None, ge=1, le=65535)
    security: str | None = Field(None, max_length=20)
    username: str | None = Field(None, max_length=200)
    password: str | None = Field(None, max_length=500)
    auth_method: str | None = Field(None, max_length=30)
    oauth_tenant_id: str | None = Field(None, max_length=100)
    oauth_client_id: str | None = Field(None, max_length=100)
    daily_limit: int | None = Field(None, ge=0, le=500)
    min_interval_seconds: int | None = Field(None, ge=1, le=3600)
    template_subject: str | None = Field(None, max_length=200)
    template_body: str | None = Field(None, max_length=20000)
    sender_title: str | None = Field(None, max_length=80)
    sender_wechat: str | None = Field(None, max_length=80)
    timezone: str | None = Field(None, max_length=64)
    window_start: str | None = Field(None, max_length=5)
    window_end: str | None = Field(None, max_length=5)
    weekdays: list[int] | None = None
    jitter_seconds: int | None = Field(None, ge=0, le=600)
    auto_mark_contacted: bool | None = None
    enabled: bool | None = None


class EmailAccountTestRequest(BaseModel):
    send_test_to: str = Field(default="", max_length=254)




class EmailTemplateCreateRequest(BaseModel):
    name: str = Field(default="", max_length=80)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)
    scope: str = Field(default="personal", max_length=20)
    is_default: bool = False


class EmailTemplateRecordUpdateRequest(BaseModel):
    name: str = Field(default="", max_length=80)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)


class EmailTemplateUpdateRequest(BaseModel):
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)


class EmailSignatureUpdateRequest(BaseModel):
    enabled: bool = True
    brand_name: str = Field(default="", max_length=120)
    tagline: str = Field(default="", max_length=200)
    website: str = Field(default="", max_length=500)
    contact_email: str = Field(default="", max_length=254)
    contact_phone: str = Field(default="", max_length=60)
    contact_wechat: str = Field(default="", max_length=80)
    address: str = Field(default="", max_length=300)
    footer_text: str = Field(default="", max_length=300)
    accent_color: str = Field(default="#1c1917", max_length=7)


class CreatorEmailCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    label: str = Field(default="", max_length=80)
    is_primary: bool = False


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
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/email/accounts")
def list_email_accounts(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    rows = db.list_email_accounts(int(actor["id"]))
    return {"items": [_email_account_payload(row, actor) for row in rows]}


@app.post("/api/email/accounts")
def create_email_account(
    payload: EmailAccountCreateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    scope = payload.scope.strip().lower() or "personal"
    if (
        payload.security.strip().lower() == "none"
        and not _plaintext_smtp_allowed()
    ):
        raise HTTPException(400, "未启用明文 SMTP，请使用 SSL 或 STARTTLS")
    if scope == "shared" and actor.get("role") != "admin":
        raise HTTPException(403, "只有管理员可以创建共享发件账号")
    try:
        validate_microsoft_oauth_account(payload.model_dump())
    except EmailSendError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        token = encrypt_secret(payload.password)
    except EmailKeyError as exc:
        raise HTTPException(400, str(exc)) from exc
    policy = _account_policy({}, payload, creating=True)
    try:
        account_id = db.create_email_account(
            scope=scope,
            owner_user_id=int(actor["id"]) if scope == "personal" else None,
            label=payload.label,
            from_name=payload.from_name,
            from_email=payload.from_email,
            reply_to=payload.reply_to,
            host=payload.host,
            port=payload.port,
            security=payload.security,
            username=payload.username,
            password_encrypted=token,
            key_fingerprint=key_fingerprint() or "",
            daily_limit=payload.daily_limit,
            auth_method=payload.auth_method,
            oauth_tenant_id=payload.oauth_tenant_id,
            oauth_client_id=payload.oauth_client_id,
            min_interval_seconds=payload.min_interval_seconds,
            sender_title=payload.sender_title,
            sender_wechat=payload.sender_wechat,
            **policy,
            created_by=int(actor["id"]),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.account_created",
        f"email_account:{account_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"scope": scope, "host": payload.host, "from_email": payload.from_email},
    )
    row = db.get_email_account(account_id)
    return _email_account_payload(row or {}, actor)


@app.patch("/api/email/accounts/{account_id}")
def update_email_account(
    account_id: int,
    payload: EmailAccountUpdateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = _email_account_for_actor(db, account_id, actor)
    if not row:
        raise HTTPException(404, "发件账号不存在")
    _require_email_account_manager(row, actor)
    if (
        payload.security is not None
        and payload.security.strip().lower() == "none"
        and not _plaintext_smtp_allowed()
    ):
        raise HTTPException(400, "未启用明文 SMTP，请使用 SSL 或 STARTTLS")
    fields: dict[str, Any] = {}
    for name in (
        "label",
        "from_name",
        "from_email",
        "reply_to",
        "host",
        "port",
        "security",
        "username",
        "auth_method",
        "oauth_tenant_id",
        "oauth_client_id",
        "daily_limit",
        "min_interval_seconds",
        "sender_title",
        "sender_wechat",
        "enabled",
    ):
        value = getattr(payload, name)
        if value is not None:
            fields[name] = value
    if any(
        getattr(payload, name, None) is not None
        for name in (
            "template_subject",
            "template_body",
            "timezone",
            "window_start",
            "window_end",
            "weekdays",
            "jitter_seconds",
            "auto_mark_contacted",
        )
    ):
        fields.update(_account_policy(row, payload))
    try:
        validate_microsoft_oauth_account({**row, **fields})
    except EmailSendError as exc:
        raise HTTPException(400, str(exc)) from exc
    if payload.password:
        try:
            fields["password_encrypted"] = encrypt_secret(payload.password)
        except EmailKeyError as exc:
            raise HTTPException(400, str(exc)) from exc
        fields["key_fingerprint"] = key_fingerprint() or ""
    password_changed = bool(payload.password)
    try:
        db.update_email_account(account_id, **fields)
        if password_changed:
            db.clear_email_account_auth(account_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.account_updated",
        f"email_account:{account_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"fields": sorted(fields)},
    )
    updated = db.get_email_account(account_id)
    return _email_account_payload(updated or {}, actor)


@app.delete("/api/email/accounts/{account_id}")
def delete_email_account(
    account_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = _email_account_for_actor(db, account_id, actor)
    if not row:
        raise HTTPException(404, "发件账号不存在")
    _require_email_account_manager(row, actor)
    try:
        db.delete_email_account(account_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.account_deleted",
        f"email_account:{account_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"scope": row.get("scope"), "host": row.get("host")},
    )
    return {"deleted": True}


@app.post("/api/email/accounts/{account_id}/test")
def test_email_account(
    account_id: int,
    payload: EmailAccountTestRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _enforce_action_limit(f"email-test:{actor['id']}:{account_id}")
    row = _email_account_for_actor(db, account_id, actor)
    if not row:
        raise HTTPException(404, "发件账号不存在")
    if not bool(row.get("enabled")):
        raise HTTPException(400, "发件账号已停用")
    password = _account_password(row)
    target = payload.send_test_to.strip()
    if (
        target
        and actor.get("role") != "admin"
        and target.lower() != str(row.get("from_email") or "").lower()
    ):
        raise HTTPException(403, "测试邮件只能发送到当前发件邮箱")
    if target:
        try:
            suppressed = db.email_is_suppressed(target)
        except ValueError as exc:
            raise HTTPException(400, "测试收件邮箱格式不正确") from exc
        if suppressed:
            raise HTTPException(400, "测试收件邮箱在退订名单中，已拒绝发送")
    try:
        credential = get_smtp_credential(row, password)
        result = test_smtp(row, credential, send_test_to=target)
    except EmailSendError as exc:
        db.mark_email_account_test(account_id, str(exc))
        if getattr(exc, "kind", "") == "auth":
            db.mark_email_account_auth_failed(account_id, str(exc))
        db.audit(
            actor["id"],
            "email.account_tested",
            f"email_account:{account_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"ok": False},
        )
        raise HTTPException(400, str(exc)) from exc
    db.mark_email_account_test(account_id, None)
    db.clear_email_account_auth(account_id)
    db.audit(
        actor["id"],
        "email.account_tested",
        f"email_account:{account_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "ok": True,
            "sent_test": result.get("sent_test", False),
            "send_test_to": target,
        },
    )
    return result


@app.get("/api/creators/{platform}/{user_id}/emails")
def list_creator_emails(
    platform: str,
    user_id: str,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return {"items": db.creator_emails(platform, user_id)}


@app.post("/api/creators/{platform}/{user_id}/emails")
def add_creator_email(
    platform: str,
    user_id: str,
    payload: CreatorEmailCreateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        item = db.add_creator_email(
            platform,
            user_id,
            payload.email,
            label=payload.label,
            is_primary=payload.is_primary,
            source="manual",
            created_by=int(actor["id"]),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "creator.email_added",
        f"{platform}:{user_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"email_id": item.get("id")},
    )
    return item


@app.delete("/api/email/creator-emails/{email_id}")
def delete_creator_email(
    email_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.delete_creator_email(email_id)
    if not row:
        raise HTTPException(404, "达人邮箱不存在")
    db.audit(
        actor["id"],
        "creator.email_deleted",
        f"{row['platform']}:{row['user_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"email_id": email_id},
    )
    return {"deleted": True}


@app.post("/api/email/creator-emails/{email_id}/primary")
def set_primary_creator_email(
    email_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.set_primary_creator_email(email_id)
    if not row:
        raise HTTPException(404, "达人邮箱不存在")
    db.audit(
        actor["id"],
        "creator.email_primary",
        f"{row['platform']}:{row['user_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"email_id": email_id},
    )
    return row



class EmailRecipientInput(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)
    nickname: str = Field(default="", max_length=120)


class EmailCampaignCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    account_id: int
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    scheduled_start: str | None = None
    schedule: bool = True
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    window_start: str = Field(default="09:00", max_length=5)
    window_end: str = Field(default="18:00", max_length=5)
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5])
    interval_seconds: int = Field(default=60, ge=1, le=3600)
    jitter_seconds: int = Field(default=30, ge=0, le=600)
    daily_limit: int = Field(default=20, ge=0, le=500)
    auto_mark_contacted: bool = False
    recipients: list[EmailRecipientInput] = Field(min_length=1, max_length=500)


class EmailCampaignScheduleRequest(BaseModel):
    scheduled_start: str | None = None
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    window_start: str = Field(default="09:00", max_length=5)
    window_end: str = Field(default="18:00", max_length=5)
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5])
    interval_seconds: int = Field(default=60, ge=1, le=3600)
    jitter_seconds: int = Field(default=30, ge=0, le=600)
    daily_limit: int = Field(default=20, ge=0, le=500)


class EmailCampaignUpdateRequest(BaseModel):
    name: str | None = Field(None, max_length=80)
    account_id: int | None = None
    subject: str | None = Field(None, max_length=200)
    body: str | None = Field(None, max_length=20000)
    timezone: str | None = Field(None, max_length=64)
    window_start: str | None = Field(None, max_length=5)
    window_end: str | None = Field(None, max_length=5)
    weekdays: list[int] | None = None
    interval_seconds: int | None = Field(None, ge=1, le=3600)
    jitter_seconds: int | None = Field(None, ge=0, le=600)
    daily_limit: int | None = Field(None, ge=0, le=500)
    auto_mark_contacted: bool | None = None


class EmailPreviewRequest(BaseModel):
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)
    platform: str = Field(default="", max_length=20)
    user_id: str = Field(default="", max_length=200)


class EmailSuppressionCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    reason: str = Field(default="", max_length=200)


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


@app.get("/api/email/targets")
def list_email_targets(
    search: str = "",
    platform: str = "",
    round_id: int | None = None,
    owner: str = "all",
    has_email: bool | None = None,
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(50, ge=1, le=200),
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    if owner not in {"", "all", "unassigned"} and not owner.isdigit():
        raise HTTPException(400, "负责人筛选无效")
    return db.email_targets(
        search=search,
        platform=platform,
        round_id=round_id,
        owner=owner,
        has_email=has_email,
        page=page,
        page_size=page_size,
        cooldown_days=settings.email_cooldown_days,
        creator_cooldown_days=settings.email_creator_cooldown_days,
    )



class EmailOutboxRecipient(BaseModel):
    platform: str = Field(min_length=1, max_length=40)
    user_id: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)
    nickname: str = Field(default="", max_length=120)


class EmailOutboxSendRequest(BaseModel):
    account_id: int
    template_id: int | None = None
    recipients: list[EmailOutboxRecipient] = Field(min_length=1, max_length=200)


class EmailRetryRequest(BaseModel):
    confirm_unknown: bool = False


class EmailUnknownResolveRequest(BaseModel):
    delivered: bool


@app.get("/api/email/outbox")
def email_outbox(
    search: str = "",
    platform: str = "",
    round_id: int | None = None,
    owner: str = "all",
    status: str = "",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(50, ge=1, le=200),
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    if owner not in {"", "all", "unassigned"} and not owner.isdigit():
        raise HTTPException(400, "负责人筛选无效")
    result = db.email_outbox(
        search=search,
        platform=platform,
        round_id=round_id,
        owner=owner,
        status=status,
        page=page,
        page_size=page_size,
        cooldown_days=settings.email_cooldown_days,
        creator_cooldown_days=settings.email_creator_cooldown_days,
    )
    for item in result["items"]:
        item["can_manage"] = bool(
            actor.get("role") == "admin"
            or int(item.get("campaign_created_by") or 0) == int(actor["id"])
        )
    return result


@app.post("/api/email/outbox/send")
def send_email_outbox(
    payload: EmailOutboxSendRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    account = _email_account_for_actor(db, payload.account_id, actor)
    if not account:
        raise HTTPException(404, "发件账号不存在")
    if not bool(account.get("enabled")):
        raise HTTPException(400, "发件账号已停用")
    if str(account.get("auth_error") or "").strip():
        raise HTTPException(400, "发件账号认证失败，请先更新密码并测试")
    _enforce_action_limit(f"email-outbox-send:{actor['id']}")
    if not settings.public_url:
        raise HTTPException(
            400,
            "请先在 .env 配置 CODATA_PUBLIC_URL，确保外联邮件包含可用的退订链接",
        )
    template = (
        _template_for_actor(db, payload.template_id, actor)
        if payload.template_id is not None
        else db.get_default_email_template(int(actor["id"]))
    )
    subject = str(template.get("subject") or "").strip()
    body = str(template.get("body") or "")
    if not subject or not body.strip():
        raise HTTPException(400, "请先配置并可用的邮件模板")
    _validate_email_template(subject, body)
    try:
        weekdays = json.loads(account.get("weekdays") or "[1,2,3,4,5]")
    except ValueError:
        weekdays = [1, 2, 3, 4, 5]
    interval = max(1, int(account.get("min_interval_seconds") or 60))
    try:
        result = db.create_email_campaign(
            name=f"发件 {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            account_id=payload.account_id,
            subject=subject,
            body=body,
            timezone=str(account.get("timezone") or "Asia/Shanghai"),
            window_start=str(account.get("window_start") or "09:00"),
            window_end=str(account.get("window_end") or "18:00"),
            weekdays=json.dumps(weekdays),
            interval_seconds=interval,
            jitter_seconds=int(account.get("jitter_seconds") or 0),
            daily_limit=int(account.get("daily_limit") or 0),
            auto_mark_contacted=bool(account.get("auto_mark_contacted")),
            recipients=[item.model_dump() for item in payload.recipients],
            created_by=int(actor["id"]),
            scheduled_start=None,
            schedule=True,
            policy_mode="account",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.outbox_queued",
        f"email_campaign:{result['campaign_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "account_id": payload.account_id,
            "queued": result["inserted"],
            "skipped": len(result["skipped"]),
        },
    )
    return {
        "queued": result["inserted"],
        "skipped": result["skipped"],
        "account_id": payload.account_id,
    }


@app.post("/api/email/outbox/{recipient_id}/retry")
def retry_outbox_recipient(
    recipient_id: int,
    http_request: Request,
    payload: EmailRetryRequest | None = None,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    recipient = db.email_recipient(recipient_id)
    if not recipient:
        raise HTTPException(404, "收件人不存在")
    if not _campaign_for_actor(db, int(recipient["campaign_id"]), actor):
        raise HTTPException(404, "收件人不存在")
    try:
        db.retry_email_recipient(
            recipient_id,
            confirm_unknown=bool(payload and payload.confirm_unknown),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.outbox_retried",
        f"email_recipient:{recipient_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"ok": True}


@app.post("/api/email/outbox/{recipient_id}/resolve")
def resolve_outbox_unknown(
    recipient_id: int,
    payload: EmailUnknownResolveRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    recipient = db.email_recipient(recipient_id)
    if not recipient:
        raise HTTPException(404, "收件人不存在")
    if not _campaign_for_actor(db, int(recipient["campaign_id"]), actor):
        raise HTTPException(404, "收件人不存在")
    try:
        db.resolve_email_unknown(
            recipient_id,
            delivered=payload.delivered,
            actor_user_id=int(actor["id"]),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.outbox_unknown_resolved",
        f"email_recipient:{recipient_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"delivered": payload.delivered},
    )
    return {"ok": True, "delivered": payload.delivered}


@app.post("/api/email/outbox/{recipient_id}/cancel")
def cancel_outbox_recipient(
    recipient_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    recipient = db.email_recipient(recipient_id)
    if not recipient:
        raise HTTPException(404, "收件人不存在")
    if not _campaign_for_actor(db, int(recipient["campaign_id"]), actor):
        raise HTTPException(404, "收件人不存在")
    try:
        db.cancel_email_recipient(recipient_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.outbox_cancelled",
        f"email_recipient:{recipient_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"ok": True}


@app.post("/api/email/campaigns/preview")
def preview_email_campaign(
    payload: EmailPreviewRequest,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if payload.platform and payload.user_id:
        creator = db.get_creator(payload.platform, payload.user_id)
        context = creator_context(creator or {})
    else:
        context = {
            "nickname": "示例达人",
            "platform": "xhs",
            "user_id": "example-user",
            "fans": "12,345",
            "profile_url": "https://www.xiaohongshu.com/user/profile/example",
        }
    context.update(
        {
            "account_name": "NIHPLOD 中国",
            "sender_name": "Jessi Zhang",
            "sender_email": "pr@nihplod.cn",
            "sender_title": "品牌经理",
            "sender_wechat": "jessi3587",
        }
    )
    return {
        "subject": render_template(payload.subject, context),
        "body": render_template(payload.body, context),
        "context": context,
    }


@app.get("/api/email/campaigns")
def list_email_campaigns(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    rows = db.list_email_campaigns(
        int(actor["id"]), is_admin=actor.get("role") == "admin"
    )
    return {"items": [ _campaign_payload(row) for row in rows ]}


@app.post("/api/email/campaigns")
def create_email_campaign(
    payload: EmailCampaignCreateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _enforce_action_limit(f"email-campaign:{actor['id']}")
    account = _email_account_for_actor(db, payload.account_id, actor)
    if not account:
        raise HTTPException(404, "发件账号不存在")
    if not bool(account.get("enabled")):
        raise HTTPException(400, "发件账号已停用")
    if payload.schedule and not settings.public_url:
        raise HTTPException(
            400,
            "请先在 .env 配置 CODATA_PUBLIC_URL，确保外联邮件包含可用的退订链接",
        )
    schedule = _validate_email_schedule(
        timezone=payload.timezone,
        window_start=payload.window_start,
        window_end=payload.window_end,
        weekdays=payload.weekdays,
        interval_seconds=payload.interval_seconds,
        jitter_seconds=payload.jitter_seconds,
        daily_limit=payload.daily_limit,
        scheduled_start=payload.scheduled_start,
    )
    allowed_variables = {name for name, _label in TEMPLATE_VARIABLES}
    unknown_variables = sorted(
        set(
            re.findall(
                r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}",
                f"{payload.subject}\n{payload.body}",
            )
        )
        - allowed_variables
    )
    if unknown_variables:
        raise HTTPException(400, f"模板包含未知变量：{', '.join(unknown_variables)}")
    recipients: list[dict[str, Any]] = []
    for recipient in payload.recipients:
        try:
            normalized = normalize_email_address(recipient.email)
        except ValueError as exc:
            raise HTTPException(400, f"达人 {recipient.user_id} 的邮箱无效") from exc
        if not db.get_creator(recipient.platform, recipient.user_id):
            raise HTTPException(400, f"达人 {recipient.user_id} 不存在")
        data = recipient.model_dump()
        data["email"] = normalized
        recipients.append(data)
    try:
        result = db.create_email_campaign(
            name=payload.name,
            account_id=payload.account_id,
            subject=payload.subject,
            body=payload.body,
            timezone=schedule["timezone"],
            window_start=schedule["window_start"],
            window_end=schedule["window_end"],
            weekdays=schedule["weekdays"],
            interval_seconds=schedule["interval_seconds"],
            jitter_seconds=schedule["jitter_seconds"],
            daily_limit=schedule["daily_limit"],
            auto_mark_contacted=payload.auto_mark_contacted,
            recipients=recipients,
            created_by=int(actor["id"]),
            scheduled_start=schedule["scheduled_start"],
            schedule=payload.schedule,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.campaign_created",
        f"email_campaign:{result['campaign_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "account_id": payload.account_id,
            "recipients": result["inserted"],
            "skipped": len(result["skipped"]),
            "scheduled": payload.schedule,
        },
    )
    row = db.email_campaign_detail(result["campaign_id"])
    data = _campaign_payload(row or {})
    data["skipped"] = result["skipped"]
    return data


@app.patch("/api/email/campaigns/{campaign_id}")
def update_email_campaign(
    campaign_id: int,
    payload: EmailCampaignUpdateRequest,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    fields: dict[str, Any] = {}
    if payload.account_id is not None:
        account = _email_account_for_actor(db, payload.account_id, actor)
        if not account or not bool(account.get("enabled")):
            raise HTTPException(400, "发件账号不可用")
        fields["account_id"] = payload.account_id
    for name in ("name", "subject", "body"):
        value = getattr(payload, name)
        if value is not None:
            fields[name] = value
    if payload.auto_mark_contacted is not None:
        fields["auto_mark_contacted"] = 1 if payload.auto_mark_contacted else 0
    if any(
        value is not None
        for value in (
            payload.timezone,
            payload.window_start,
            payload.window_end,
            payload.weekdays,
            payload.interval_seconds,
            payload.jitter_seconds,
            payload.daily_limit,
        )
    ):
        current = db.email_campaign_detail(campaign_id) or {}
        schedule = _validate_email_schedule(
            timezone=payload.timezone or current.get("timezone") or "Asia/Shanghai",
            window_start=payload.window_start or current.get("window_start") or "09:00",
            window_end=payload.window_end or current.get("window_end") or "18:00",
            weekdays=payload.weekdays
            if payload.weekdays is not None
            else (json.loads(current.get("weekdays") or "[1,2,3,4,5]")),
            interval_seconds=payload.interval_seconds
            if payload.interval_seconds is not None
            else int(current.get("interval_seconds") or 60),
            jitter_seconds=payload.jitter_seconds
            if payload.jitter_seconds is not None
            else int(current.get("jitter_seconds") or 0),
            daily_limit=payload.daily_limit
            if payload.daily_limit is not None
            else int(current.get("daily_limit") or 0),
        )
        fields.update(schedule)
    try:
        db.update_email_campaign(campaign_id, **fields)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    row = db.email_campaign_detail(campaign_id)
    return _campaign_payload(row or {})


@app.post("/api/email/campaigns/{campaign_id}/schedule")
def schedule_email_campaign(
    campaign_id: int,
    payload: EmailCampaignScheduleRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    if not settings.public_url:
        raise HTTPException(
            400,
            "请先在 .env 配置 CODATA_PUBLIC_URL，确保外联邮件包含可用的退订链接",
        )
    recipients = db.email_campaign_recipients(campaign_id, page_size=1)
    if recipients["total"] == 0:
        raise HTTPException(400, "发件任务没有收件人")
    schedule = _validate_email_schedule(
        timezone=payload.timezone,
        window_start=payload.window_start,
        window_end=payload.window_end,
        weekdays=payload.weekdays,
        interval_seconds=payload.interval_seconds,
        jitter_seconds=payload.jitter_seconds,
        daily_limit=payload.daily_limit,
        scheduled_start=payload.scheduled_start,
    )
    try:
        db.schedule_email_campaign(campaign_id, **schedule)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.campaign_scheduled",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"scheduled_start": schedule["scheduled_start"]},
    )
    row = db.email_campaign_detail(campaign_id)
    return _campaign_payload(row or {})


@app.post("/api/email/campaigns/{campaign_id}/cancel")
def cancel_email_campaign(
    campaign_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    try:
        db.cancel_email_campaign(campaign_id, reason="用户取消")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.campaign_cancelled",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    row = db.email_campaign_detail(campaign_id)
    return _campaign_payload(row or {})


@app.delete("/api/email/campaigns/{campaign_id}")
def delete_email_campaign(
    campaign_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    try:
        db.delete_email_campaign(campaign_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.campaign_deleted",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"deleted": True}


@app.get("/api/email/campaigns/{campaign_id}")
def get_email_campaign(
    campaign_id: int,
    status: str = "",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(50, ge=1, le=200),
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = _campaign_for_actor(db, campaign_id, actor)
    if not row:
        raise HTTPException(404, "发件任务不存在")
    recipients = db.email_campaign_recipients(
        campaign_id, status=status, page=page, page_size=page_size
    )
    return {
        "campaign": _campaign_payload(row),
        "recipients": recipients["items"],
        "creation_skips": db.email_campaign_skips(campaign_id),
        "total": recipients["total"],
        "page": recipients["page"],
        "page_size": recipients["page_size"],
    }



@app.post("/api/email/campaigns/{campaign_id}/pause")
def pause_email_campaign(
    campaign_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    changed = db.pause_email_campaign(campaign_id, "用户暂停")
    if not changed:
        raise HTTPException(400, "当前状态不能暂停")
    db.audit(
        actor["id"],
        "email.campaign_paused",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    row = db.email_campaign_detail(campaign_id)
    return _campaign_payload(row or {})


@app.post("/api/email/campaigns/{campaign_id}/resume")
def resume_email_campaign(
    campaign_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    changed = db.resume_email_campaign(campaign_id)
    if not changed:
        raise HTTPException(400, "只有已暂停的任务可以恢复")
    db.audit(
        actor["id"],
        "email.campaign_resumed",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    row = db.email_campaign_detail(campaign_id)
    return _campaign_payload(row or {})


@app.post("/api/email/campaigns/{campaign_id}/retry-failed")
def retry_failed_email_recipients(
    campaign_id: int,
    http_request: Request,
    payload: EmailRetryRequest | None = None,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件任务不存在")
    try:
        changed = db.retry_failed_email_recipients(
            campaign_id,
            confirm_unknown=bool(payload and payload.confirm_unknown),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.campaign_retried",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"recipients": changed},
    )
    row = db.email_campaign_detail(campaign_id)
    return {**_campaign_payload(row or {}), "retried": changed}



@app.get("/api/email/worker-status")
def email_worker_status(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    state = db.email_worker_status()
    heartbeat = str(state.get("heartbeat_at") or "")
    stale = True
    if heartbeat:
        try:
            stamp = datetime.fromisoformat(heartbeat.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stale = (datetime.now(timezone.utc) - stamp).total_seconds() > 120
        except ValueError:
            stale = True
    state.pop("owner", None)
    return {
        **state,
        "stale": stale,
        "public_url_configured": bool(settings.public_url),
    }


@app.post("/api/email/accounts/{account_id}/resume-paused")
def resume_paused_email_campaigns(
    account_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, int]:
    account = _email_account_for_actor(db, account_id, actor)
    if not account:
        raise HTTPException(404, "发件账号不存在")
    _require_email_account_manager(account, actor)
    if not bool(account.get("enabled")):
        raise HTTPException(400, "发件账号已停用，请先启用后再恢复任务")
    resumed = db.resume_paused_campaigns_for_account(account_id)
    if resumed:
        db.audit(
            actor["id"],
            "email.campaigns_resumed",
            f"email_account:{account_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"resumed": resumed},
        )
    return {"resumed": resumed}


def _unsubscribe_page(title: str, message: str, *, token: str = "", confirm: bool = False) -> str:
    form = ""
    if confirm:
        form = (
            f'<form method="post" action="/api/email/unsubscribe?token={token}">'
            '<button type="submit">确认退订</button></form>'
        )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:#f5f5f4;
color:#1c1917;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
main{{background:#fff;padding:40px;border-radius:16px;max-width:420px;width:90%;
box-shadow:0 10px 30px rgba(0,0,0,.08);text-align:center}}
h1{{font-size:20px;margin:0 0 12px}}p{{color:#57534e;line-height:1.6}}
button{{margin-top:24px;padding:10px 24px;border:0;border-radius:999px;
background:#1c1917;color:#fff;font-size:14px;cursor:pointer}}
</style></head><body><main><h1>{title}</h1><p>{message}</p>{form}</main></body></html>"""


@app.api_route("/api/email/unsubscribe", methods=["GET", "POST"])
def email_unsubscribe(
    request: Request,
    token: str = "",
    db: Database = Depends(get_db),
) -> HTMLResponse:
    client_ip = _client_ip(request)
    if request.method == "POST":
        _enforce_action_limit(f"unsubscribe:{client_ip}")
        result = db.apply_email_unsubscribe(token)
        if not result:
            return HTMLResponse(
                _unsubscribe_page("退订链接无效", "链接无效或已过期，请直接回复邮件联系发件人。"),
                status_code=400,
            )
        db.audit(
            None,
            "email.unsubscribed",
            result["email"],
            client_ip,
            request.headers.get("user-agent", ""),
            details={"source": "link", "skipped": result["skipped_recipients"]},
        )
        return HTMLResponse(
            _unsubscribe_page("已退订", "该邮箱已加入退订名单，今后不会再收到自动邮件。")
        )
    info = db.get_email_unsubscribe_token(token)
    if not info:
        return HTMLResponse(
            _unsubscribe_page("退订链接无效", "链接无效或已过期，请直接回复邮件联系发件人。"),
            status_code=400,
        )
    masked = str(info.get("email") or "")
    if "@" in masked:
        local, domain = masked.split("@", 1)
        masked = (local[:2] + "***@" + domain) if len(local) > 2 else ("***@" + domain)
    return HTMLResponse(
        _unsubscribe_page(
            "确认退订",
            f"将停止向 {masked} 发送自动邮件。点击下方按钮确认。",
            token=token,
            confirm=True,
        )
    )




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


@app.get("/api/email/templates")
def list_email_templates(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    rows = db.email_templates_for_user(int(actor["id"]))
    return {
        "items": [_template_record_payload(row, actor) for row in rows],
        "default_id": int(
            (db.get_default_email_template(int(actor["id"])) or {}).get("id") or 0
        ),
    }


@app.post("/api/email/templates")
def create_email_template_record(
    payload: EmailTemplateCreateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    scope = "shared" if payload.scope == "shared" else "personal"
    if scope == "shared" and actor.get("role") != "admin":
        raise HTTPException(403, "只有管理员可以创建共享模板")
    subject = str(payload.subject or "").strip()
    body = str(payload.body or "")
    if not subject or not body.strip():
        raise HTTPException(400, "请填写邮件主题和正文模板")
    _validate_email_template(subject, body)
    try:
        row = db.create_email_template(
            name=payload.name,
            subject=subject,
            body=body,
            scope=scope,
            owner_user_id=int(actor["id"]) if scope == "personal" else None,
            is_default=payload.is_default,
            created_by=int(actor["id"]),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.template_created",
        f"email_template:{row.get('id')}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"scope": scope},
    )
    return _template_record_payload(row, actor)


@app.put("/api/email/templates/{template_id}")
def update_email_template_record(
    template_id: int,
    payload: EmailTemplateRecordUpdateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = _template_for_actor(db, template_id, actor)
    if not _can_manage_template(row, actor):
        raise HTTPException(403, "无权修改该模板")
    subject = str(payload.subject or "").strip()
    body = str(payload.body or "")
    if not subject or not body.strip():
        raise HTTPException(400, "请填写邮件主题和正文模板")
    _validate_email_template(subject, body)
    row = db.update_email_template_record(
        template_id,
        name=payload.name,
        subject=subject,
        body=body,
        updated_by=int(actor["id"]),
    )
    db.audit(
        actor["id"],
        "email.template_updated",
        f"email_template:{template_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return _template_record_payload(row, actor)


@app.delete("/api/email/templates/{template_id}")
def delete_email_template_record(
    template_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, bool]:
    row = _template_for_actor(db, template_id, actor)
    if not _can_manage_template(row, actor):
        raise HTTPException(403, "无权删除该模板")
    try:
        db.delete_email_template(template_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.template_deleted",
        f"email_template:{template_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"deleted": True}


@app.post("/api/email/templates/{template_id}/default")
def set_default_email_template_record(
    template_id: int,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = _template_for_actor(db, template_id, actor)
    if not _can_manage_template(row, actor):
        raise HTTPException(403, "无权修改该模板")
    row = db.set_default_email_template(template_id)
    return _template_record_payload(row, actor)


@app.get("/api/email/template")
def get_email_template(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.get_email_template()
    return {
        "subject": row.get("subject") or "",
        "body": row.get("body") or "",
        "updated_at": row.get("updated_at") or "",
        "can_manage": actor.get("role") == "admin",
    }


@app.put("/api/email/template")
def update_email_template(
    payload: EmailTemplateUpdateRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    subject = str(payload.subject or "").strip()
    body = str(payload.body or "")
    if not subject or not body.strip():
        raise HTTPException(400, "请填写邮件主题和正文模板")
    _validate_email_template(subject, body)
    row = db.update_email_template(
        subject=subject, body=body, updated_by=int(admin["id"])
    )
    db.audit(
        admin["id"],
        "email.template_updated",
        "email_template:1",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {
        "subject": row.get("subject") or "",
        "body": row.get("body") or "",
        "updated_at": row.get("updated_at") or "",
        "can_manage": True,
    }


@app.post("/api/email/template/preview")
def preview_email_template(
    payload: EmailTemplateUpdateRequest,
    actor: dict[str, Any] = Depends(require_email_sender),
) -> dict[str, str]:
    subject = str(payload.subject or "")
    body = str(payload.body or "")
    _validate_email_template(subject, body)
    context = {
        "nickname": "示例达人",
        "platform": "xhs",
        "user_id": "example-user",
        "fans": "12,345",
        "profile_url": "https://www.xiaohongshu.com/user/profile/example",
        "account_name": "NIHPLOD 中国",
        "sender_name": "Jessi Zhang",
        "sender_email": "pr@nihplod.cn",
        "sender_title": "品牌经理",
        "sender_wechat": "jessi3587",
    }
    return {
        "subject": render_template(subject, context),
        "body": render_template(body, context),
    }


@app.get("/api/email/signature")
def get_email_signature(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return _signature_payload(db.get_email_signature(), actor)


@app.put("/api/email/signature")
def update_email_signature(
    payload: EmailSignatureUpdateRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    fields = _validate_signature_payload(payload)
    row = db.update_email_signature(updated_by=int(admin["id"]), **fields)
    db.audit(
        admin["id"],
        "email.signature_updated",
        "email_signature:1",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"enabled": fields["enabled"]},
    )
    return _signature_payload(row, admin)


@app.post("/api/email/signature/logo")
async def upload_email_signature_logo(
    file: UploadFile = File(...),
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read(settings.email_asset_max_bytes + 1)
    if not data:
        raise HTTPException(400, "Logo 文件为空")
    if len(data) > settings.email_asset_max_bytes:
        raise HTTPException(413, "Logo 文件过大")
    ext, content_type = _detect_logo_type(data)
    root = _email_asset_root()
    root.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    target = root / filename
    target.write_bytes(data)
    old = str(db.get_email_signature().get("logo_path") or "")
    row = db.set_email_signature_logo(
        logo_path=filename,
        logo_content_type=content_type,
        updated_by=int(admin["id"]),
    )
    if old and old != filename:
        old_path = root / old
        try:
            old_path.relative_to(root)
            old_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    db.audit(
        admin["id"],
        "email.signature_logo_uploaded",
        "email_signature:1",
        details={"bytes": len(data), "content_type": content_type},
    )
    return _signature_payload(row, admin)


@app.delete("/api/email/signature/logo")
def delete_email_signature_logo(
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.get_email_signature()
    old = str(row.get("logo_path") or "")
    row = db.clear_email_signature_logo(updated_by=int(admin["id"]))
    if old:
        path = _email_asset_root() / old
        try:
            path.relative_to(_email_asset_root())
            path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    db.audit(admin["id"], "email.signature_logo_deleted", "email_signature:1")
    return _signature_payload(row, admin)


@app.get("/api/email/signature/logo")
def get_email_signature_logo(db: Database = Depends(get_db)) -> FileResponse:
    row = db.get_email_signature()
    filename = str(row.get("logo_path") or "")
    if not re.match(r"^[a-f0-9]{32}\.(png|jpg|webp)$", filename):
        raise HTTPException(404, "Logo 不存在")
    path = _email_asset_root() / filename
    try:
        path.relative_to(_email_asset_root())
    except ValueError as exc:
        raise HTTPException(404, "Logo 不存在") from exc
    if not path.is_file():
        raise HTTPException(404, "Logo 不存在")
    return FileResponse(
        path,
        media_type=str(row.get("logo_content_type") or "application/octet-stream"),
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/api/email/signature/preview")
def preview_email_signature(
    payload: EmailSignatureUpdateRequest,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    fields = _validate_signature_payload(payload)
    saved = db.get_email_signature()
    preview_sig = {**saved, **fields, "enabled": True}
    logo_url = signature_logo_url(preview_sig, settings.public_url)
    if not logo_url and saved.get("logo_path"):
        logo_url = f"/api/email/signature/logo?v={quote(str(saved.get('updated_at') or ''), safe='')}"
    unsubscribe_url = (
        f"{settings.public_url.rstrip('/')}/api/email/unsubscribe?token=preview"
        if settings.public_url
        else ""
    )
    text, html_body = compose_email_bodies(
        body="你好，这是一封预览邮件。\n\n这里会显示你的邮件正文。",
        signature=preview_sig,
        public_url=settings.public_url,
        unsubscribe_url=unsubscribe_url,
        contact=str(saved.get("contact_email") or ""),
        logo_url=logo_url,
    )
    return {"html": html_body or "", "text": text}

@app.get("/api/email/suppressions")
def list_email_suppressions(
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return {"items": db.email_suppressions()}


@app.post("/api/email/suppressions")
def add_email_suppression(
    payload: EmailSuppressionCreateRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        item = db.add_email_suppression(
            payload.email,
            reason=payload.reason,
            source="manual",
            created_by=int(admin["id"]),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "email.suppression_added",
        payload.email,
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return item


@app.delete("/api/email/suppressions/{suppression_id}")
def delete_email_suppression(
    suppression_id: int,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.delete_email_suppression(suppression_id):
        raise HTTPException(404, "退订记录不存在")
    db.audit(
        admin["id"],
        "email.suppression_deleted",
        str(suppression_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"deleted": True}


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


@app.put("/api/settings/dataflow-token")
@serialized_settings_update
def update_dataflow_token(
    payload: DataflowTokenRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    global settings
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(400, "访问令牌不能为空")
    if len(token) > 4000:
        raise HTTPException(400, "访问令牌过长")
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise HTTPException(400, "访问令牌不能包含换行或控制字符")

    candidate = replace(settings, token=token)
    balance = None
    if payload.verify:
        if not candidate.host:
            raise HTTPException(400, "请先配置 DATAFLOW_HOST 再验证令牌")
        try:
            balance = _fetch_balance(candidate)
        except Exception as exc:
            raise HTTPException(400, f"令牌验证失败：{_public_error(exc)}") from exc
        if (
            isinstance(balance, dict)
            and balance.get("remaining") is None
            and balance.get("remaining_native") is None
        ):
            raise HTTPException(400, "令牌验证失败：余额接口未返回有效余额")

    try:
        set_key(str(ENV_PATH), "DATAFLOW_TOKEN", token, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, f"保存访问令牌失败：{exc}") from exc
    os.environ["DATAFLOW_TOKEN"] = token
    settings = candidate
    db.audit(admin["id"], "settings.dataflow_token_updated", "dataflow", _client_ip(request), request.headers.get("user-agent", ""))
    return {**_settings_payload(include_paths=True), "balance": balance}


@app.put("/api/settings/rnote-token")
@serialized_settings_update
def update_rnote_token(
    payload: RnoteTokenRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    global settings
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(400, "访问令牌不能为空")
    if len(token) > 4000:
        raise HTTPException(400, "访问令牌过长")
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise HTTPException(400, "访问令牌不能包含换行或控制字符")

    candidate = replace(settings, rnote_api_key=token)
    balance = None
    if payload.verify:
        try:
            balance = _fetch_balance(candidate, "rnote")
        except Exception as exc:
            raise HTTPException(400, f"令牌验证失败：{_public_error(exc)}") from exc
        if (
            isinstance(balance, dict)
            and balance.get("remaining") is None
            and balance.get("remaining_native") is None
        ):
            raise HTTPException(400, "令牌验证失败：余额接口未返回有效余额")

    try:
        set_key(str(ENV_PATH), "RNOTE_API_KEY", token, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, f"保存访问令牌失败：{exc}") from exc
    os.environ["RNOTE_API_KEY"] = token
    settings = candidate
    db.audit(
        admin["id"],
        "settings.rnote_token_updated",
        "rnote",
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return {**_settings_payload(include_paths=True), "balance": balance}


@app.put("/api/settings/providers/{provider_id}/token")
@serialized_settings_update
def update_provider_token(
    provider_id: str,
    payload: ProviderTokenRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    global settings
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(400, "访问令牌不能为空")
    if len(token) > 4000:
        raise HTTPException(400, "访问令牌过长")
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise HTTPException(400, "访问令牌不能包含换行或控制字符")
    try:
        registry = load_registry(settings)
        provider = registry.provider(provider_id)
    except PlatformConfigError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not provider.api_key_env:
        raise HTTPException(400, "该服务商不支持在设置页更新令牌")
    verified = False
    balance = None
    if payload.verify:
        try:
            candidate_settings = load_settings(require_credentials=False)
            candidate_registry = load_registry(
                candidate_settings,
                credential_overrides={provider.api_key_env: token},
            )
            option = None
            platform_code = "xhs"
            for platform in candidate_registry.platforms.values():
                if provider_id in platform.providers:
                    option = platform.providers[provider_id]
                    platform_code = platform.code
                    break
            if option is None:
                raise RuntimeError("未找到该服务商的平台配置")
            candidate = build_provider(candidate_settings, option, platform_code)
            try:
                if candidate.supports_balance:
                    result = candidate.balance()
                    if (
                        result.remaining_tokens is None
                        and result.remaining_native is None
                    ):
                        raise RuntimeError("余额接口未返回有效余额")
                    balance = {
                        "remaining": result.remaining_tokens,
                        "remaining_native": float(result.remaining_native)
                        if result.remaining_native is not None
                        else None,
                        "currency": result.currency,
                        "tokens": result.remaining_tokens,
                        "text": result.text,
                    }
                    verified = True
            finally:
                candidate.close()
        except Exception as exc:
            raise HTTPException(400, "令牌校验失败，请检查后重试") from exc
    try:
        set_key(str(ENV_PATH), provider.api_key_env, token, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, "保存访问令牌失败") from exc
    os.environ[provider.api_key_env] = token
    settings = load_settings(require_credentials=False)
    db.audit(
        admin["id"],
        "settings.provider_token_updated",
        provider_id,
        _client_ip(request),
        request.headers.get("user-agent", ""),
        details={"verified": verified},
    )
    return {**_settings_payload(include_paths=True), "balance": balance, "verified": verified}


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


@app.get("/api/balance")
def api_balance(
    http_request: Request, provider: str = "dataflow"
) -> dict[str, Any]:
    actor = require_collector(http_request)
    _enforce_action_limit(f"balance:{actor['id']}")
    provider = provider.strip().lower()
    if provider in {"dataflow", "rnote"}:
        if provider == "rnote":
            if not settings.rnote_api_key:
                return {"remaining": None, "text": "未配置 RNOTE_API_KEY", "currency": "USD"}
        elif not settings.host or not settings.token:
            return {"remaining": None, "text": "未配置 Host/Token", "currency": "token"}
        try:
            return _fetch_balance(settings, provider)
        except Exception as exc:
            return {
                "remaining": None,
                "text": f"查询失败：{_public_error(exc)}",
                "currency": "USD" if provider == "rnote" else "token",
            }
    try:
        return _fetch_extra_balance(provider)
    except Exception as exc:
        return {
            "remaining": None,
            "text": f"查询失败：{_public_error(exc)}",
            "currency": "",
        }


@app.get("/api/rounds")
def list_rounds(
    http_request: Request,
    include_archived: bool = False,
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    if include_archived:
        require_admin(http_request)
    jobs = db.latest_jobs_by_round()
    visible = _round_names_visible()
    items: list[dict[str, Any]] = []
    for row in db.list_rounds(include_archived=include_archived):
        payload = _round_dict(row)
        payload["job"] = _job_dict(jobs.get(int(row["id"]))) if visible else None
        items.append(payload)
    return items


@app.post("/api/rounds")
def create_round(
    request: CreateRoundRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    collector: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    words = []
    for word in request.keywords:
        word = str(word).strip()
        if word and word not in words:
            words.append(word)
    if not words:
        raise HTTPException(400, "至少需要一个关键词")
    platform_code = request.platform.strip().lower()
    provider_code = request.provider.strip().lower()
    try:
        registry = load_registry(settings)
        platform = registry.platform(platform_code)
        if provider_code not in {"auto", "cheapest", "default", *platform.providers.keys()}:
            raise PlatformConfigError(f"未知服务商: {provider_code}")
        if request.start:
            registry.resolve(platform_code, provider_code)
    except PlatformConfigError as exc:
        raise HTTPException(400, str(exc)) from exc

    try:
        round_id = db.create_round(
            words,
            pages=max(1, int(request.pages)),
            max_creators=int(request.max_creators) if request.max_creators else None,
            name=(request.name or "").strip() or None,
            category=(request.category or "").strip() or None,
            platform=platform_code,
            provider=provider_code,
        )
    except ValueError as exc:
        text = str(exc)
        message = (
            "轮次名称已存在"
            if "UNIQUE constraint failed: rounds.name" in text
            else text
        )
        raise HTTPException(400, message) from exc
    except Exception as exc:
        text = str(exc)
        message = (
            "轮次名称已存在"
            if "UNIQUE constraint failed: rounds.name" in text
            else "创建轮次失败，请检查参数"
        )
        raise HTTPException(400, message) from exc

    job_id = None
    if request.start:
        try:
            job_id, _ = start_round_job(
                db,
                settings,
                round_id,
                refresh_users=request.refresh_users,
                created_by=int(collector["id"]),
            )
        except JobBusyError as exc:
            db.delete_round(round_id)
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            db.delete_round(round_id)
            raise HTTPException(500, "任务启动失败，请稍后重试") from exc
    db.audit(
        collector["id"],
        "round.created",
        str(round_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"keywords": words, "platform": platform_code, "provider": provider_code},
    )
    return {"round": _round_payload(db, round_id), "job_id": job_id}


@app.get("/api/rounds/{round_id}")
def get_round(round_id: int, db: Database = Depends(get_db)) -> dict[str, Any]:
    return _round_payload(db, round_id)


@app.get("/api/rounds/{round_id}/impact")
def round_impact(
    round_id: int,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        return db.round_impact(round_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/rounds/{round_id}/archive")
def archive_round(
    round_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        db.archive_round(round_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "round.archived",
        str(round_id),
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return _round_payload(db, round_id)


@app.post("/api/rounds/{round_id}/restore")
def restore_round(
    round_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        db.restore_round(round_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    db.audit(
        admin["id"],
        "round.restored",
        str(round_id),
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return _round_payload(db, round_id)


@app.delete("/api/rounds/{round_id}")
def purge_round(
    round_id: int,
    payload: PurgeRoundRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row:
        raise HTTPException(404, "轮次不存在")
    if (payload.confirm_name or "").strip() != str(round_row.get("name") or ""):
        raise HTTPException(400, "轮次名称确认不匹配")
    impact = db.round_impact(round_id)
    if not impact["can_purge"]:
        if impact["jobs_active"]:
            raise HTTPException(400, "该轮次仍有运行中的任务，请先取消")
        if impact.get("live_process"):
            raise HTTPException(400, "上一任务进程仍在退出，请稍后再试")
        raise HTTPException(400, "该轮次仍关联线索，不能永久删除；请使用归档")
    backup = db.backup(f"round-{round_id}-delete")
    try:
        result = db.delete_round(round_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "round.purged",
        str(round_id),
        _client_ip(request),
        request.headers.get("user-agent", ""),
        details={"impact": impact, "backup": str(backup)},
    )
    db.prune_backups(
        settings.backup_retention_days, settings.backup_retention_count, apply=True
    )
    return {**result, "backup": str(backup), "impact": impact}


@app.post("/api/rounds/{round_id}/run")
def run_round(
    round_id: int,
    request: RunRoundRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    collector: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row:
        raise HTTPException(404, "轮次不存在")
    if round_row.get("archived_at"):
        raise HTTPException(400, "已归档轮次不能运行采集，请先恢复")
    previous_provider = round_row.get("provider") or "auto"
    platform_code = str(round_row.get("platform") or "xhs")
    provider_code = (request.provider or round_row.get("provider") or "auto").strip().lower()
    try:
        registry = load_registry(settings)
        registry.resolve(platform_code, provider_code)
        if provider_code not in {"auto", "cheapest", "default"}:
            db.update_round(round_id, provider=provider_code)
        elif request.provider:
            db.update_round(round_id, provider=provider_code)
    except PlatformConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        job_id, log_path = start_round_job(
            db,
            settings,
            round_id,
            refresh_users=request.refresh_users,
            force=request.force,
            created_by=int(collector["id"]),
        )
    except JobBusyError as exc:
        db.update_round(round_id, provider=previous_provider)
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        db.update_round(round_id, provider=previous_provider)
        raise HTTPException(500, "任务启动失败，请稍后重试") from exc
    db.audit(
        collector["id"],
        "round.started",
        str(round_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"job_id": job_id, "provider": provider_code, "force": request.force},
    )
    return {"job_id": job_id, "log": str(log_path), "job": _job_dict(db.latest_job(round_id))}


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


@app.get("/api/creators")
def list_all_creators(
    http_request: Request,
    round_id: int | None = None,
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    tier: str | None = None,
    direction: str | None = None,
    source: str | None = None,
    source_mode: str = Query("any", pattern="^(any|all)$"),
    label: str | None = None,
    owner: str | None = None,
    cooperation: str | None = None,
    cooperation_stale_days: int | None = Query(None, ge=1, le=365),
    min_fans: int | None = Query(None, ge=0),
    max_fans: int | None = Query(None, ge=0),
    only_unenriched: bool = False,
    needs_action: bool = False,
    sort: str = "fans",
    order: str = "desc",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(50, ge=1, le=200),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    filters = _all_creator_filters(
        status, tier, direction, source, cooperation, cooperation_stale_days
    )
    actor = require_user(http_request)
    result = db.query_creators(
        round_id,
        platform=platform,
        search=search,
        source_mode=source_mode,
        labels=_csv(label),
        owner=_validated_owner_filter(owner),
        min_fans=min_fans,
        max_fans=max_fans,
        only_unenriched=only_unenriched,
        needs_action=needs_action,
        action_actor_id=int(actor["id"]),
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
        **filters,
    )
    result["items"] = [_creator_dict(row) for row in result["items"]]
    return result


@app.get("/api/creators/owners")
def creator_owners(db: Database = Depends(get_db)) -> list[dict[str, Any]]:
    return db.creator_owner_options()


@app.get("/api/creators/facets")
def all_creator_facets(
    round_id: int | None = None,
    platform: str | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    return db.creator_facets(round_id, platform=platform)


@app.get("/api/rounds/{round_id}/creators")
def list_creators(
    round_id: int,
    http_request: Request,
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    tier: str | None = None,
    direction: str | None = None,
    source: str | None = None,
    source_mode: str = Query("any", pattern="^(any|all)$"),
    label: str | None = None,
    owner: str | None = None,
    cooperation: str | None = None,
    cooperation_stale_days: int | None = Query(None, ge=1, le=365),
    min_fans: int | None = Query(None, ge=0),
    max_fans: int | None = Query(None, ge=0),
    only_unenriched: bool = False,
    needs_action: bool = False,
    sort: str = "fans",
    order: str = "desc",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(50, ge=1, le=200),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    actor = require_user(http_request)
    result = db.query_creators(
        round_id,
        platform=platform,
        search=search,
        statuses=_validated_statuses(status),
        tiers=_csv(tier),
        directions=_csv(direction),
        sources=_csv(source),
        source_mode=source_mode,
        labels=_csv(label),
        owner=_validated_owner_filter(owner),
        cooperation=_validated_cooperation_filters(cooperation),
        cooperation_stale_days=cooperation_stale_days,
        min_fans=min_fans,
        max_fans=max_fans,
        only_unenriched=only_unenriched,
        needs_action=needs_action,
        action_actor_id=int(actor["id"]),
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )
    result["items"] = [_creator_dict(row) for row in result["items"]]
    return result


@app.get("/api/rounds/{round_id}/facets")
def creator_facets(
    round_id: int,
    platform: str | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    return db.creator_facets(round_id, platform=platform)


def _ensure_creator_exists(
    db: Database,
    round_id: int,
    platform: str,
    user_id: str,
) -> dict[str, Any]:
    owner = db.creator_owner(round_id, platform, user_id)
    if not owner:
        raise HTTPException(404, "达人不存在")
    return owner


@app.get("/api/rounds/{round_id}/creators/{platform}/{user_id}")
def get_creator(
    round_id: int,
    platform: str,
    user_id: str,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return _detail_payload(db, round_id, platform, user_id)


@app.patch("/api/rounds/{round_id}/creators/{platform}/{user_id}")
def update_creator(
    round_id: int,
    platform: str,
    user_id: str,
    request: UpdateCreatorRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    owner_before = _ensure_creator_exists(db, round_id, platform, user_id)
    creator_before = db.get_creator(platform, user_id) or {}
    status = _validated_status(request.status)
    cooperation_status = _validated_cooperation_status(
        request.cooperation_status, allow_empty=True
    )
    expected_cooperation_status = _validated_cooperation_status(
        request.expected_cooperation_status, allow_empty=True
    )
    if request.expected_status is not None:
        expected = normalize_status(request.expected_status, default="")
        if expected not in STATUS_CODES:
            raise HTTPException(400, "无效的期望状态")
    has_review_changes = any(
        value is not None
        for value in (
            request.status,
            request.match_direction,
            request.tags_manual,
            request.remark,
        )
    )
    try:
        db.update_review(
            round_id,
            platform,
            user_id,
            status=status,
            cooperation_status=cooperation_status,
            match_direction=request.match_direction,
            tags_manual=request.tags_manual,
            remark=request.remark,
            expected_updated_at=request.expected_updated_at,
            expected_status=request.expected_status,
            expected_cooperation_status=expected_cooperation_status,
            expected_cooperation_updated_at=request.expected_cooperation_updated_at,
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    creator_after = db.get_creator(platform, user_id) or {}
    if (
        owner_before.get("owner_user_id") is None
        and creator_after.get("follow_up_user_id") == actor["id"]
    ):
        db.audit(
            actor["id"],
            "creator.claimed",
            f"{round_id}:{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "auto": True,
                "source": "review" if has_review_changes else "cooperation",
            },
        )
    if has_review_changes:
        db.audit(
            actor["id"],
            "creator.review_updated",
            f"{round_id}:{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "status": status,
                "match_direction": request.match_direction,
                "tags_manual": request.tags_manual,
                "remark": request.remark,
            },
        )
    cooperation_before = creator_before.get("cooperation_status") or ""
    cooperation_after = creator_after.get("cooperation_status") or ""
    if cooperation_before != cooperation_after:
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": cooperation_before,
                "to": cooperation_after,
                "auto": request.cooperation_status is None,
                "batch": False,
            },
        )
    return _detail_payload(db, round_id, platform, user_id)


@app.post("/api/rounds/{round_id}/creators/batch")
def batch_update(
    round_id: int,
    request: BatchUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    actor = require_user(http_request)
    if request.set_owner and actor.get("role") != "admin":
        raise HTTPException(403, "只有管理员可以批量调整跟进人")
    if request.set_owner and request.owner_user_id is not None:
        target_user = db.get_user(int(request.owner_user_id))
        if not target_user or target_user.get("disabled"):
            raise HTTPException(400, "跟进人不存在或已禁用")
    auto_claim_targets = 0
    has_review_changes = any(
        value is not None
        for value in (
            request.status,
            request.cooperation_status,
            request.match_direction,
            request.tags_manual,
            request.remark,
        )
    )
    if not request.set_owner and has_review_changes:
        for item in request.items:
            owner = db.creator_owner(round_id, item.platform, item.user_id)
            if owner and owner.get("owner_user_id") is None:
                auto_claim_targets += 1
    status = _validated_status(request.status)
    cooperation_status = _validated_cooperation_status(
        request.cooperation_status, allow_empty=True
    )
    for item in request.items:
        _validated_cooperation_status(
            item.expected_cooperation_status, allow_empty=True
        )
    try:
        result = db.bulk_update_review(
            round_id,
            [item.model_dump() for item in request.items],
            status=status,
            cooperation_status=cooperation_status,
            match_direction=request.match_direction,
            tags_manual=request.tags_manual,
            remark=request.remark,
            claim_user_id=int(actor["id"]),
            set_owner=request.set_owner,
            owner_user_id=request.owner_user_id,
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if auto_claim_targets > 0:
        db.audit(
            actor["id"],
            "creator.claimed_bulk",
            str(round_id),
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"count": auto_claim_targets, "auto": True},
        )
    has_review_fields = any(
        value is not None
        for value in (
            request.status,
            request.match_direction,
            request.tags_manual,
            request.remark,
        )
    )
    if has_review_fields or request.set_owner:
        db.audit(
            actor["id"],
            "creator.review_bulk_updated",
            str(round_id),
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "changed": result["changed"],
                "conflicts": len(result["conflicts"]),
                "status": status,
                "match_direction": request.match_direction,
                "tags_manual": request.tags_manual,
                "remark": request.remark,
                "set_owner": request.set_owner,
                "owner_user_id": request.owner_user_id,
            },
        )
    for change in result.get("cooperation_changes", []):
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{change['platform']}:{change['user_id']}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": change["previous_status"],
                "to": change["status"],
                "auto": False,
                "batch": True,
            },
        )
    for item in result.get("enrolled", []):
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{item['platform']}:{item['user_id']}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": "",
                "to": "not_contacted",
                "auto": True,
                "batch": True,
            },
        )
    return result


@app.get("/api/cooperation-cases/{case_id}")
def get_cooperation_case(
    case_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    require_user(http_request)
    return _cooperation_case_payload(db, case_id)


@app.post("/api/cooperation-cases")
def create_cooperation_case(
    request: CooperationCaseCreateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    status = None
    if request.status is not None and str(request.status).strip():
        status = _validated_cooperation_status(request.status, allow_empty=False)
    try:
        created = db.create_cooperation_case(
            request.platform,
            request.user_id,
            status,
            note=request.note,
            created_by=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.case_created",
        f"cooperation_case:{created['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"platform": request.platform, "user_id": request.user_id},
    )
    payload = _cooperation_case_payload(db, int(created["case_id"]))
    payload["created"] = created
    return payload


@app.post("/api/cooperation-cases/{case_id}/status")
def update_cooperation_case_status(
    case_id: int,
    request: CooperationCaseStatusRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    status = _validated_cooperation_status(request.status, allow_empty=False)
    try:
        result = db.update_cooperation_case_status(
            case_id,
            status,
            note=request.note,
            expected_updated_at=request.expected_updated_at,
            actor_user_id=int(actor["id"]),
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.status_changed",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "from": result.get("previous_status") or "",
            "to": result.get("status") or "",
            "note": bool(request.note),
        },
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload


@app.post("/api/cooperation-cases/{case_id}/complete")
def complete_cooperation_case(
    case_id: int,
    request: CooperationCompleteRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    works = [_validate_work_payload(item.model_dump()) for item in request.works]
    try:
        result = db.complete_cooperation_case(
            case_id,
            note=request.note,
            works=works,
            expected_updated_at=request.expected_updated_at,
            actor_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "cooperation.completed",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"works": len(works)},
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload


@app.post("/api/cooperation-cases/{case_id}/notes")
def add_cooperation_case_note(
    case_id: int,
    request: CooperationCaseNoteRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    try:
        result = db.add_cooperation_note(
            case_id, request.note, actor_user_id=int(actor["id"])
        )
    except ValueError as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.note_added",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload


@app.patch("/api/cooperation-cases/{case_id}")
def update_cooperation_case_summary(
    case_id: int,
    request: CooperationCaseSummaryRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    try:
        result = db.update_cooperation_case_summary(
            case_id,
            request.summary,
            expected_updated_at=request.expected_updated_at,
            actor_user_id=int(actor["id"]),
        )
    except ValueError as exc:
        raise _case_error(exc) from exc
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload


@app.post("/api/cooperation-cases/{case_id}/correct")
def correct_cooperation_case_status(
    case_id: int,
    request: CooperationCorrectionRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_admin(http_request)
    status = _validated_cooperation_status(request.status, allow_empty=False)
    try:
        result = db.correct_cooperation_status(
            case_id,
            status,
            note=request.note,
            actor_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.status_corrected",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"to": status, "note": request.note},
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload


@app.post("/api/cooperation-cases/{case_id}/attachments")
async def upload_cooperation_attachment(
    case_id: int,
    http_request: Request,
    file: UploadFile = File(...),
    category: str = Form("other"),
    description: str = Form(""),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    if category not in COOPERATION_ATTACHMENT_CATEGORIES:
        raise HTTPException(400, "无效的附件分类")
    if len(description) > 500:
        raise HTTPException(400, "附件说明过长")
    detail = db.cooperation_case_detail(int(case_id))
    if not detail:
        raise HTTPException(404, "合作记录不存在")
    original_name = re.sub(
        r"[\r\n\"]+", "_", Path(file.filename or "attachment").name
    )[:255]
    if not original_name:
        raise HTTPException(400, "附件文件名不能为空")
    content_type = (
        file.content_type
        or mimetypes.guess_type(original_name)[0]
        or "application/octet-stream"
    )
    if content_type not in settings.attachment_allowed_types:
        raise HTTPException(400, "不支持该附件类型")
    case_dir = _attachment_root() / str(int(case_id))
    case_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(original_name).suffix[:20]
    storage_name = f"{uuid.uuid4().hex}{suffix}"
    storage_key = f"cooperation_attachments/{int(case_id)}/{storage_name}"
    final_path = settings.output_dir / storage_key
    temp_path = case_dir / f".{uuid.uuid4().hex}.tmp"
    digest = hashlib.sha256()
    size = 0
    try:
        with temp_path.open("wb") as target:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > settings.attachment_max_bytes:
                    raise HTTPException(413, "附件超过大小限制")
                digest.update(chunk)
                target.write(chunk)
        with temp_path.open("rb") as handle:
            head = handle.read(64)
        if head.startswith((b"MZ", b"\x7fELF")):
            raise HTTPException(400, "附件内容疑似可执行文件")
        temp_path.replace(final_path)
        created = db.add_cooperation_attachment(
            case_id,
            original_name=original_name,
            storage_key=storage_key,
            content_type=content_type,
            size_bytes=size,
            sha256=digest.hexdigest(),
            category=category,
            description=description.strip(),
            uploaded_by=int(actor["id"]),
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise
    db.audit(
        actor["id"],
        "cooperation.attachment_uploaded",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "attachment_id": created["id"],
            "name": original_name,
            "size": size,
            "category": category,
        },
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["uploaded_attachment_id"] = created["id"]
    return payload


@app.get("/api/cooperation-attachments/{attachment_id}")
def download_cooperation_attachment(
    attachment_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> FileResponse:
    actor = require_user(http_request)
    row = db.get_cooperation_attachment(attachment_id)
    if not row or row.get("deleted_at"):
        raise HTTPException(404, "附件不存在")
    path = (settings.output_dir / str(row["storage_key"])).resolve()
    root = settings.output_dir.resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "附件文件不存在")
    db.audit(
        actor["id"],
        "cooperation.attachment_downloaded",
        f"cooperation_case:{row['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"attachment_id": attachment_id, "name": row.get("original_name")},
    )
    return FileResponse(
        path,
        media_type=row.get("content_type") or "application/octet-stream",
        filename=row.get("original_name") or "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.delete("/api/cooperation-attachments/{attachment_id}")
def delete_cooperation_attachment(
    attachment_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    row = db.get_cooperation_attachment(attachment_id)
    if not row or row.get("deleted_at"):
        raise HTTPException(404, "附件不存在")
    if actor.get("role") != "admin" and int(row.get("uploaded_by") or 0) != int(actor["id"]):
        raise HTTPException(403, "只能删除自己上传的附件")
    try:
        result = db.delete_cooperation_attachment(
            attachment_id, actor_user_id=int(actor["id"])
        )
    except ValueError as exc:
        raise _case_error(exc) from exc
    if result.get("changed"):
        storage_key = str(row.get("storage_key") or "").strip()
        if storage_key:
            root = settings.output_dir.resolve()
            path = (settings.output_dir / storage_key).resolve()
            if path.is_relative_to(root) and path.exists():
                trash_dir = settings.output_dir / "trash"
                trash_dir.mkdir(parents=True, exist_ok=True)
                target = trash_dir / (
                    f"cooperation-attachment-{int(attachment_id)}-"
                    f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{path.name}"
                )
                try:
                    shutil.move(str(path), str(target))
                except OSError:
                    path.unlink(missing_ok=True)
    db.audit(
        actor["id"],
        "cooperation.attachment_deleted",
        f"cooperation_case:{row['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"attachment_id": attachment_id, "name": row.get("original_name")},
    )
    payload = _cooperation_case_payload(db, int(row["case_id"]))
    payload["change"] = result
    return payload


@app.post("/api/cooperation-cases/{case_id}/works")
def add_cooperation_work(
    case_id: int,
    request: CooperationWorkRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    work = _validate_work_payload(request.model_dump())
    try:
        result = db.add_cooperation_work(
            case_id, work, actor_user_id=int(actor["id"])
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "cooperation.work_added",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"work_id": result["id"]},
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload


@app.patch("/api/cooperation-works/{work_id}")
def update_cooperation_work(
    work_id: int,
    request: CooperationWorkRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    existing = db.get_cooperation_work(work_id)
    if not existing:
        raise HTTPException(404, "作品不存在")
    work = _validate_work_payload(request.model_dump())
    try:
        result = db.update_cooperation_work(
            work_id, work, actor_user_id=int(actor["id"])
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "cooperation.work_updated",
        f"cooperation_case:{existing['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"work_id": work_id},
    )
    payload = _cooperation_case_payload(db, int(existing["case_id"]))
    payload["change"] = result
    return payload


@app.delete("/api/cooperation-works/{work_id}")
def delete_cooperation_work(
    work_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    existing = db.get_cooperation_work(work_id)
    if not existing:
        raise HTTPException(404, "作品不存在")
    result = db.delete_cooperation_work(
        work_id, actor_user_id=int(actor["id"])
    )
    db.audit(
        actor["id"],
        "cooperation.work_deleted",
        f"cooperation_case:{existing['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"work_id": work_id},
    )
    payload = _cooperation_case_payload(db, int(existing["case_id"]))
    payload["change"] = result
    return payload


@app.get("/api/cooperation-cases/{case_id}/export")
def export_cooperation_case(
    case_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> FileResponse:
    actor = require_user(http_request)
    payload = _cooperation_case_payload(db, case_id)
    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    temp_path = Path(temp.name)
    temp.close()
    manifest: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            case_json = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
            archive.writestr("case.json", case_json)
            manifest.append({
                "path": "case.json",
                "sha256": hashlib.sha256(case_json.encode("utf-8")).hexdigest(),
            })
            for attachment in payload["attachments"]:
                row = db.get_cooperation_attachment(int(attachment["id"]))
                if not row or row.get("deleted_at"):
                    continue
                path = (settings.output_dir / str(row["storage_key"])).resolve()
                if not path.is_relative_to(settings.output_dir.resolve()) or not path.is_file():
                    continue
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", attachment["original_name"])[:120]
                archive_name = f"attachments/{attachment['id']}_{safe_name or 'attachment'}"
                archive.write(path, archive_name)
                manifest.append({
                    "path": archive_name,
                    "sha256": attachment["sha256"],
                    "attachment_id": attachment["id"],
                    "original_name": attachment["original_name"],
                })
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2)
            archive.writestr("manifest.json", manifest_bytes)
        db.audit(
            actor["id"],
            "cooperation.evidence_exported",
            f"cooperation_case:{case_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"attachments": len(payload["attachments"])},
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        temp_path,
        media_type="application/zip",
        filename=f"cooperation_case_{case_id}.zip",
        background=BackgroundTask(os.unlink, temp_path),
    )


@app.delete("/api/cooperation-cases/{case_id}")
def delete_cooperation_case(
    case_id: int,
    payload: DeleteCooperationCaseRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not payload.confirm:
        raise HTTPException(400, "请确认删除该合作记录")
    if not db.cooperation_case_detail(int(case_id)):
        raise HTTPException(404, "合作记录不存在")
    backup = db.backup(f"cooperation-case-{case_id}-delete")
    try:
        result = db.delete_cooperation_case(int(case_id))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    case_attachment_dir = _attachment_root() / str(int(case_id))
    if case_attachment_dir.exists():
        trash_dir = settings.output_dir / "trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        target = trash_dir / (
            f"cooperation-case-{int(case_id)}-"
            f"{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        )
        try:
            shutil.move(str(case_attachment_dir), str(target))
        except OSError:
            shutil.rmtree(case_attachment_dir, ignore_errors=True)
    root = settings.output_dir.resolve()
    for storage_key in result.pop("storage_keys", []):
        path = (settings.output_dir / str(storage_key)).resolve()
        if path.is_relative_to(root):
            path.unlink(missing_ok=True)
    db.audit(
        admin["id"],
        "cooperation.case_deleted",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "seq": result["seq"],
            "status": result["status"],
            "impact": result["impact"],
            "backup": str(backup),
        },
    )
    db.prune_backups(
        settings.backup_retention_days, settings.backup_retention_count, apply=True
    )
    return {**result, "deleted": True, "backup": str(backup)}


@app.patch("/api/creators/{platform}/{user_id}/cooperation")
def update_creator_cooperation(
    platform: str,
    user_id: str,
    request: CooperationUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    status = _validated_cooperation_status(request.status, allow_empty=True)
    expected = _validated_cooperation_status(
        request.expected_status, allow_empty=True
    )
    try:
        result = db.update_cooperation(
            platform,
            user_id,
            status,
            expected_status=expected,
            expected_updated_at=request.expected_updated_at,
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        message = str(exc)
        if "不存在" in message:
            raise HTTPException(404, message) from exc
        raise HTTPException(409, message) from exc
    if result.get("changed"):
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": result.get("previous_status") or "",
                "to": result.get("status") or "",
                "auto": False,
                "batch": False,
            },
        )
    if result.get("claimed"):
        db.audit(
            actor["id"],
            "creator.claimed",
            f"{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"auto": True, "source": "cooperation"},
        )
    result["cooperation_status"] = result.get("status") or ""
    result["cooperation_status_label"] = _cooperation_label(
        result.get("status")
    )
    return result


@app.post("/api/creators/cooperation/batch")
def batch_update_cooperation(
    request: CooperationBatchRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    status = _validated_cooperation_status(request.status, allow_empty=True)
    for item in request.items:
        _validated_cooperation_status(item.expected_status, allow_empty=True)
    try:
        result = db.bulk_update_cooperation(
            [item.model_dump() for item in request.items],
            status,
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(400, str(exc)) from exc
    for change in result.get("changes", []):
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{change['platform']}:{change['user_id']}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": change.get("previous_status") or "",
                "to": change.get("status") or "",
                "auto": False,
                "batch": True,
            },
        )
    claimed = sum(1 for change in result.get("changes", []) if change.get("claimed"))
    if claimed:
        db.audit(
            actor["id"],
            "creator.claimed_bulk",
            "cooperation",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"count": claimed, "auto": True, "source": "cooperation"},
        )
    return {
        "changed": result.get("changed", 0),
        "conflicts": result.get("conflicts", []),
        "claimed": claimed,
    }


@app.post("/api/rounds/{round_id}/creators/{platform}/{user_id}/claim")
def claim_creator(
    round_id: int,
    platform: str,
    user_id: str,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    try:
        result = db.claim_creator(round_id, platform, user_id, int(actor["id"]))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not result["ok"]:
        owner = result.get("owner_username") or "其他成员"
        raise HTTPException(409, f"该达人已由 {owner} 跟进")
    db.audit(
        actor["id"],
        "creator.claimed",
        f"{round_id}:{platform}:{user_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"already_mine": result.get("already_mine", False)},
    )
    return _detail_payload(db, round_id, platform, user_id)


@app.post("/api/rounds/{round_id}/creators/{platform}/{user_id}/release")
def release_creator(
    round_id: int,
    platform: str,
    user_id: str,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    owner = db.creator_owner(round_id, platform, user_id)
    if not owner:
        raise HTTPException(404, "达人不存在")
    current = owner.get("owner_user_id")
    if current is None:
        return _detail_payload(db, round_id, platform, user_id)
    if int(current) != int(actor["id"]) and actor.get("role") != "admin":
        raise HTTPException(403, "只能结束自己的跟进")
    result = db.release_creator(
        round_id,
        platform,
        user_id,
        expected_owner_user_id=int(current),
    )
    if not result["ok"]:
        raise HTTPException(409, "跟进状态已变化，请刷新后重试")
    previous = result.get("previous")
    if previous:
        db.audit(
            actor["id"],
            "creator.released",
            f"{round_id}:{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"owner_user_id": previous.get("owner_user_id")},
        )
    return _detail_payload(db, round_id, platform, user_id)


@app.post("/api/rounds/{round_id}/creators/{platform}/{user_id}/assign")
def assign_creator(
    round_id: int,
    platform: str,
    user_id: str,
    request: CreatorAssignRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    owner = db.creator_owner(round_id, platform, user_id)
    if not owner:
        raise HTTPException(404, "达人不存在")
    current = owner.get("owner_user_id")
    if actor.get("role") != "admin":
        if current is None or int(current) != int(actor["id"]):
            raise HTTPException(403, "只能转交自己跟进的达人")
    target = request.owner_user_id
    if target is not None:
        target_user = db.get_user(int(target))
        if not target_user or target_user.get("disabled"):
            raise HTTPException(400, "跟进人不存在或已禁用")
    try:
        db.assign_creator(
            round_id,
            platform,
            user_id,
            owner_user_id=target,
            expected_owner_user_id=current,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "creator.assigned",
        f"{round_id}:{platform}:{user_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"previous_owner_user_id": current, "owner_user_id": target},
    )
    return _detail_payload(db, round_id, platform, user_id)


@app.post("/api/rounds/{round_id}/creators/claim")
def batch_claim_creators(
    round_id: int,
    request: BatchClaimRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    actor = require_user(http_request)
    result = db.claim_creators(
        round_id,
        [(item.platform, item.user_id) for item in request.items],
        int(actor["id"]),
    )
    db.audit(
        actor["id"],
        "creator.claimed_bulk",
        str(round_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details=result,
    )
    return result


@app.get("/api/rounds/{round_id}/job")
def latest_job(round_id: int, db: Database = Depends(get_db)) -> dict[str, Any] | None:
    if not _round_names_visible():
        return None
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    return _job_dict(db.latest_job(round_id))


@app.get("/api/leads")
def list_leads(
    round_id: int | None = None,
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    source: str | None = None,
    owner: str | None = None,
    sort: str = "updated_at",
    order: str = "desc",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(50, ge=1, le=200),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    result = db.query_leads(
        round_id=round_id,
        platform=platform,
        search=search,
        statuses=_validated_lead_statuses(status),
        sources=_csv(source),
        owner=_validated_owner_filter(owner),
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )
    result["items"] = [_lead_dict(row) for row in result["items"]]
    return result


@app.get("/api/leads/facets")
def lead_facets(
    round_id: int | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    result = db.lead_facets(round_id)
    if not _round_names_visible():
        result["rounds"] = []
    return result


@app.get("/api/leads/owners")
def lead_owners(db: Database = Depends(get_db)) -> list[dict[str, Any]]:
    return db.lead_owner_options()


LEAD_EXPORT_COLUMNS = [
    "昵称",
    "平台",
    "账号 ID",
    "平台用户 ID",
    "身份状态",
    "主页 URL",
    "原始标题",
    "来源",
    "来源轮次",
    "负责人",
    "线索状态",
    "创建时间",
    "更新时间",
    "关联达人 ID",
    "匹配轮次",
    "匹配时间",
    "转换达人 ID",
]


def _iter_lead_export_rows(
    db: Database,
    round_id: int | None,
    platform: str | None,
    search: str | None,
    statuses: list[str],
    source: str | None,
    owner: str | None,
    sort: str = "updated_at",
    order: str = "desc",
    page_size: int = 200,
) -> Generator[dict[str, Any], None, None]:
    page_size = max(1, min(200, int(page_size)))
    with db._conn:
        db._conn.execute("BEGIN")
        page = 1
        while True:
            result = db.query_leads(
                round_id=round_id,
                platform=platform,
                search=search,
                statuses=statuses,
                sources=_csv(source),
                owner=owner,
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
                include_count=False,
            )
            items = result["items"]
            for item in items:
                yield _lead_dict(item)
            if len(items) < page_size:
                break
            page += 1


def _lead_export_value(row: dict[str, Any], column: str) -> Any:
    mapping = {
        "昵称": "nickname",
        "平台": "platform_label",
        "账号 ID": "platform_handle",
        "平台用户 ID": "account_id",
        "身份状态": "identity_status_label",
        "主页 URL": "profile_url",
        "原始标题": "raw_title",
        "来源": "source_label",
        "来源轮次": "source_round_name",
        "负责人": "owner_username",
        "线索状态": "status_label",
        "创建时间": "created_at",
        "更新时间": "updated_at",
        "关联达人 ID": "matched_user_id",
        "匹配轮次": "matched_round_name",
        "匹配时间": "matched_at",
        "转换达人 ID": "converted_user_id",
    }
    value = row.get(mapping.get(column, column))
    if column == "负责人" and not value:
        return "未分配"
    return _safe_cell(value if value is not None else "")


@app.get("/api/leads/export")
def export_leads(
    export_format: str = Query("csv", alias="format", pattern="^(csv|xlsx)$"),
    round_id: int | None = None,
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    source: str | None = None,
    owner: str | None = None,
    sort: str = "updated_at",
    order: str = "desc",
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_user),
) -> Response:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    statuses = _validated_lead_statuses(status)
    owner_filter = _validated_owner_filter(owner)
    columns = _lead_export_columns(actor)
    if export_format == "csv":
        filename = "codata_leads.csv"

        def generate() -> Generator[bytes, None, None]:
            yield "\ufeff".encode("utf-8")
            buffer = io.StringIO()
            writer = csv.writer(buffer, lineterminator="\r\n")
            writer.writerow(columns)
            yield buffer.getvalue().encode("utf-8")
            with Database(settings.output_dir) as stream_db:
                for row in _iter_lead_export_rows(
                    stream_db, round_id, platform, search, statuses, source, owner_filter, sort, order
                ):
                    buffer.seek(0)
                    buffer.truncate(0)
                    writer.writerow(
                        [_lead_export_value(row, column) for column in columns]
                    )
                    yield buffer.getvalue().encode("utf-8")

        return StreamingResponse(
            generate(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    temp_path = Path(temp.name)
    temp.close()
    try:
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("线索")
        sheet.freeze_panes = "A2"
        sheet.append(columns)
        for row in _iter_lead_export_rows(
            db, round_id, platform, search, statuses, source, owner_filter, sort, order
        ):
            sheet.append([_lead_export_value(row, column) for column in columns])
        workbook.save(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        temp_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="codata_leads.xlsx",
        background=BackgroundTask(os.unlink, temp_path),
    )


@app.post("/api/leads")
def create_lead(
    payload: LeadCreateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    if not _lead_identifiable(
        payload.nickname, payload.account_id, payload.platform_handle, payload.profile_url
    ):
        raise HTTPException(400, "昵称、平台账号、用户 ID 或主页链接至少填写一项")
    if payload.source_round_id is not None and not db.get_round(payload.source_round_id):
        raise HTTPException(400, "来源轮次不存在")
    _validate_owner(db, payload.owner_user_id)
    _check_owner_change(actor, payload.owner_user_id)
    owner_id = payload.owner_user_id if payload.owner_user_id is not None else actor["id"]
    lead_id, created, revived = db.create_lead_dedup(
        platform=payload.platform.strip().lower(),
        nickname=payload.nickname.strip(),
        account_id=payload.account_id.strip(),
        platform_handle=payload.platform_handle.strip(),
        profile_url=payload.profile_url.strip(),
        raw_title=payload.raw_title.strip(),
        source=normalize_lead_source(payload.source),
        source_round_id=payload.source_round_id,
        owner_user_id=owner_id,
        raw_json=_checked_raw_json(payload.raw_json),
        created_by=actor["id"],
    )
    match_error = ""
    if created or revived:
        if getattr(settings, "lead_match_enabled", True):
            try:
                match_lead_against_creators(db, lead_id, actor_id=actor["id"])
            except Exception as exc:
                match_error = str(exc)
                print(f"[lead-match] 线索 {lead_id} 匹配失败: {exc}")
        db.audit(
            actor["id"],
            "lead.revived" if revived else "lead.created",
            str(lead_id),
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
        )
    else:
        db.audit(
            actor["id"],
            "lead.duplicate_reused",
            str(lead_id),
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
        )
    result = _lead_detail(db, lead_id)
    result["created"] = created
    result["revived"] = revived
    if match_error:
        result["match_error"] = match_error
    return result


@app.post("/api/leads/bulk")
def create_leads_bulk(
    payload: LeadBulkRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    _enforce_action_limit(f"leads-bulk:{actor['id']}")
    created: list[int] = []
    revived: list[int] = []
    existing: list[int] = []
    errors: list[dict[str, Any]] = []
    match_errors = 0
    for index, item in enumerate(payload.items, 1):
        try:
            if not _lead_identifiable(
                item.nickname, item.account_id, item.platform_handle, item.profile_url
            ):
                raise ValueError("昵称、平台账号、用户 ID 或主页链接至少填写一项")
            if item.source_round_id is not None and not db.get_round(item.source_round_id):
                raise ValueError("来源轮次不存在")
            _validate_owner(db, item.owner_user_id)
            _check_owner_change(actor, item.owner_user_id)
            lead_id, is_new, is_revived = db.create_lead_dedup(
                platform=item.platform.strip().lower(),
                nickname=item.nickname.strip(),
                account_id=item.account_id.strip(),
                platform_handle=item.platform_handle.strip(),
                profile_url=item.profile_url.strip(),
                raw_title=item.raw_title.strip(),
                source=normalize_lead_source(item.source),
                source_round_id=item.source_round_id,
                owner_user_id=item.owner_user_id if item.owner_user_id is not None else actor["id"],
                raw_json=_checked_raw_json(item.raw_json),
                created_by=actor["id"],
            )
            if is_new:
                created.append(lead_id)
            elif is_revived:
                revived.append(lead_id)
            else:
                existing.append(lead_id)
            if is_new or is_revived:
                if getattr(settings, "lead_match_enabled", True):
                    try:
                        match_lead_against_creators(db, lead_id, actor_id=actor["id"])
                    except Exception as exc:
                        match_errors += 1
                        print(f"[lead-match] 线索 {lead_id} 匹配失败: {exc}")
        except Exception as exc:
            errors.append({"index": index, "error": _public_error(exc)})
    if created:
        db.audit(
            actor["id"],
            "lead.bulk_created",
            f"{len(created)} leads",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
        )
    if revived:
        db.audit(
            actor["id"],
            "lead.bulk_revived",
            f"{len(revived)} leads",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
        )
    return {
        "created": len(created),
        "revived": len(revived),
        "existing": len(existing),
        "ids": created,
        "revived_ids": revived,
        "existing_ids": existing,
        "match_errors": match_errors,
        "errors": errors,
    }


@app.get("/api/leads/identity-health")
def lead_identity_health(db: Database = Depends(get_db)) -> dict[str, Any]:
    return db.lead_identity_health()


@app.get("/api/leads/{lead_id}")
def get_lead(lead_id: int, db: Database = Depends(get_db)) -> dict[str, Any]:
    return _lead_detail(db, lead_id)


@app.patch("/api/leads/{lead_id}")
def update_lead(
    lead_id: int,
    payload: LeadUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    _ensure_lead_owner(lead, actor, "修改")
    if lead.get("status") == "converted":
        raise HTTPException(400, "已转达人的线索不可修改")
    changes = payload.model_dump(exclude_unset=True)
    merged = {**lead, **changes}
    if not _lead_identifiable(
        merged.get("nickname"),
        merged.get("account_id"),
        merged.get("platform_handle"),
        merged.get("profile_url"),
    ):
        raise HTTPException(400, "昵称、平台账号、用户 ID 或主页链接至少保留一项")
    if "source_round_id" in changes and changes["source_round_id"] is not None:
        if not db.get_round(int(changes["source_round_id"])):
            raise HTTPException(400, "来源轮次不存在")
    if "owner_user_id" in changes:
        _validate_owner(db, changes["owner_user_id"])
        _check_owner_change(actor, changes["owner_user_id"])
    if "status" in changes:
        status = _validate_lead_status(changes["status"])
        if status == "converted":
            raise HTTPException(400, "请使用线索转换接口")
        changes["status"] = status
    if "platform" in changes:
        platform_value = str(changes["platform"] or "").strip().lower()
        if not platform_value:
            raise HTTPException(400, "平台不能为空")
        changes["platform"] = platform_value
    if "source" in changes:
        changes["source"] = normalize_lead_source(changes["source"])
    try:
        db.update_lead(lead_id, **changes)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    match_error = ""
    if {"account_id", "platform_handle", "profile_url", "platform"} & set(changes) and getattr(
        settings, "lead_match_enabled", True
    ):
        try:
            match_lead_against_creators(db, lead_id, actor_id=actor["id"])
        except Exception as exc:
            match_error = str(exc)
            print(f"[lead-match] 线索 {lead_id} 匹配失败: {exc}")
    db.audit(
        actor["id"],
        "lead.updated",
        str(lead_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"changes": changes},
    )
    result = _lead_detail(db, lead_id)
    if match_error:
        result["match_error"] = match_error
    return result


@app.post("/api/leads/{lead_id}/assign")
def assign_lead(
    lead_id: int,
    payload: LeadAssignRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    _ensure_lead_owner(lead, actor, "分配")
    if lead.get("status") == "converted":
        raise HTTPException(400, "已转达人的线索不可分配")
    _validate_owner(db, payload.owner_user_id)
    _check_owner_change(actor, payload.owner_user_id)
    previous = lead.get("owner_user_id")
    db.update_lead(lead_id, owner_user_id=payload.owner_user_id)
    db.audit(
        actor["id"],
        "lead.assigned",
        str(lead_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"from": previous, "to": payload.owner_user_id},
    )
    return _lead_detail(db, lead_id)


@app.post("/api/leads/{lead_id}/match")
def match_lead_endpoint(
    lead_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    _ensure_lead_owner(lead, actor, "匹配")
    _enforce_action_limit(f"lead-match:{actor['id']}")
    if lead.get("status") == "converted":
        raise HTTPException(400, "已转达人的线索无需重新匹配")
    stats = match_lead_against_creators(db, lead_id, actor_id=actor["id"])
    db.audit(
        actor["id"],
        "lead.match_retried",
        str(lead_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details=stats,
    )
    result = _lead_detail(db, lead_id)
    result["match"] = stats
    return result


@app.post("/api/leads/{lead_id}/verify")
def verify_lead_endpoint(
    lead_id: int,
    payload: LeadVerifyRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_converter),
) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    _ensure_lead_owner(lead, actor, "校验")
    _enforce_action_limit(f"lead-verify:{actor['id']}")
    try:
        result = verify_lead_identity(
            db,
            settings,
            lead_id,
            provider_code=payload.provider,
            account_id=payload.account_id,
            platform_handle=payload.platform_handle,
            profile_url=payload.profile_url,
            apply=payload.apply,
            confirm_mismatch=payload.confirm_mismatch,
            actor_id=actor["id"],
        )
    except (ValueError, RuntimeError, PlatformConfigError) as exc:
        raise HTTPException(400, _public_error(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"校验失败：{_public_error(exc)}") from exc
    result.pop("fetched", None)
    result["note"] = _public_error(result.get("note") or "")
    result["error"] = _public_error(result.get("error") or "")
    if result.get("applied"):
        db.audit(
            actor["id"],
            "lead.identity_verified",
            str(lead_id),
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "confidence": result.get("confidence") or "",
                "status": result.get("status") or "",
            },
        )
    return result


@app.post("/api/leads/{lead_id}/convert")
def convert_lead_endpoint(
    lead_id: int,
    payload: LeadConvertRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_converter),
) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    _ensure_lead_owner(lead, actor, "转换")
    _enforce_action_limit(f"lead-convert:{actor['id']}")
    try:
        result = convert_lead(
            db,
            settings,
            lead_id,
            account_id=payload.account_id,
            platform_handle=payload.platform_handle,
            profile_url=payload.profile_url,
            fetch=payload.fetch,
            provider_code=payload.provider,
            confirm_mismatch=payload.confirm_mismatch,
            actor_id=actor["id"],
        )
    except LeadIdentityMismatch as exc:
        raise HTTPException(409, exc.to_dict()) from exc
    except (ValueError, RuntimeError, PlatformConfigError) as exc:
        raise HTTPException(400, _public_error(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"转换失败：{_public_error(exc)}") from exc
    db.audit(
        actor["id"],
        "lead.converted",
        str(lead_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"owner_user_id": lead.get("owner_user_id") or actor["id"]},
    )
    return result


@app.get("/api/rounds/{round_id}/jobs")
def round_jobs(
    round_id: int,
    db: Database = Depends(get_db),
    collector: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    return {"items": [_job_dict(item) for item in db.jobs_for_round(round_id)]}


@app.get("/api/jobs/active")
def active_job(db: Database = Depends(get_db)) -> dict[str, Any] | None:
    if not _round_names_visible():
        return None
    db.reconcile_stale_jobs(settings.job_stale_minutes)
    payload = _job_dict(db.latest_active_job())
    if payload is not None:
        payload["active_count"] = db.count_active_jobs()
    return payload


@app.get("/api/jobs/latest")
def latest_job_overall(db: Database = Depends(get_db)) -> dict[str, Any] | None:
    if not _round_names_visible():
        return None
    db.reconcile_stale_jobs(settings.job_stale_minutes)
    payload = _job_dict(db.latest_job_overall())
    if payload is not None:
        payload["active_count"] = db.count_active_jobs()
    return payload


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(
    job_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    if job.get("status") not in ("pending", "running"):
        raise HTTPException(409, "任务已结束")
    if actor.get("role") != "admin":
        starter = job.get("created_by")
        if starter is None or int(starter) != int(actor["id"]):
            raise HTTPException(403, "只能取消自己发起的任务")
    process_terminated = terminate_job_process(
        job.get("pid"), round_id=job.get("round_id"), job_id=job_id
    )
    if not process_terminated:
        process_terminated = terminate_job_process(
            job.get("pid"), round_id=job.get("round_id"), job_id=job_id
        )
    updated = db.cancel_job(job_id, cancelled_by=int(actor["id"]))
    db.audit(
        actor["id"],
        "job.cancelled",
        str(job_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"round_id": job.get("round_id")},
    )
    return {**(_job_dict(updated) or {}), "process_terminated": process_terminated}


@app.get("/api/rounds/{round_id}/calls")
def recent_calls(
    round_id: int,
    http_request: Request,
    collector: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    actor = require_user(http_request)
    job = db.latest_job(round_id)
    rows = db.recent_api_calls(
        round_id,
        limit=30,
        job_id=int(job["id"]) if job else None,
    )
    if actor.get("role") != "admin":
        for row in rows:
            row.pop("raw_file", None)
    return rows


@app.get("/api/rounds/{round_id}/log")
def job_log(
    round_id: int,
    http_request: Request,
    lines: int = Query(200, ge=1, le=2000),
    collector: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    actor = require_user(http_request)
    show_path = actor.get("role") == "admin"
    job = db.latest_job(round_id)
    if not job:
        return {"path": "", "content": ""}
    path = settings.output_dir / "logs" / f"round_{round_id}_{job['id']}.log"
    if not path.exists():
        return {"path": str(path) if show_path else "", "content": ""}
    size = path.stat().st_size
    read_size = min(size, 512_000)
    with path.open("rb") as handle:
        handle.seek(size - read_size)
        text = handle.read().decode("utf-8", errors="replace")
    if read_size < size:
        text = text.split("\n", 1)[-1]
    content = text.splitlines()
    return {
        "path": str(path) if show_path else "",
        "content": "\n".join(content[-lines:]),
    }


def _xlsx_response(
    items: Iterable[dict[str, Any]],
    filename: str,
    columns: list[str] | None = None,
) -> FileResponse:
    headers = columns or list(EXPORT_COLUMNS)
    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    temp_path = Path(temp.name)
    temp.close()
    try:
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("达人数据")
        sheet.freeze_panes = "A2"
        for index, header in enumerate(headers, 1):
            sheet.column_dimensions[get_column_letter(index)].width = min(
                max(10, len(header) * 2 + 4), 40
            )
        sheet.append(headers)
        for item in items:
            sheet.append([_export_value(item, header) for header in headers])
        workbook.save(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        temp_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
        background=BackgroundTask(os.unlink, temp_path),
    )


@app.get("/api/rounds/{round_id}/export")
def export_round(
    round_id: int,
    http_request: Request,
    export_format: str = Query("xlsx", alias="format", pattern="^(csv|xlsx)$"),
    scope: str = Query("filtered", pattern="^(filtered|all)$"),
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    tier: str | None = None,
    direction: str | None = None,
    source: str | None = None,
    source_mode: str = Query("any", pattern="^(any|all)$"),
    label: str | None = None,
    owner: str | None = None,
    cooperation: str | None = None,
    cooperation_stale_days: int | None = Query(None, ge=1, le=365),
    min_fans: int | None = Query(None, ge=0),
    max_fans: int | None = Query(None, ge=0),
    only_unenriched: bool = False,
    needs_action: bool = False,
    sort: str = "fans",
    order: str = "desc",
    collector: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> Response:
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    if scope == "all":
        platform = None
        search = None
        status = None
        tier = None
        direction = None
        source = None
        source_mode = "any"
        label = None
        owner = None
        cooperation = None
        cooperation_stale_days = None
        min_fans = None
        max_fans = None
        only_unenriched = False
        needs_action = False
    actor = require_user(http_request)
    columns = _creator_export_columns(actor)
    filters = {
        "platform": platform,
        "search": search,
        **_all_creator_filters(
            status, tier, direction, source, cooperation, cooperation_stale_days
        ),
        "source_mode": source_mode,
        "labels": _csv(label),
        "owner": _validated_owner_filter(owner),
        "min_fans": min_fans,
        "max_fans": max_fans,
        "only_unenriched": only_unenriched,
        "needs_action": needs_action,
        "action_actor_id": int(actor["id"]),
    }
    suffix = re.sub(r"[^A-Za-z0-9_-]+", "_", platform or "all")[:40]
    if export_format == "csv":
        filename = f"codata_round_{round_id}_{suffix}_{scope}.csv"

        def generate_csv() -> Generator[bytes, None, None]:
            yield "\ufeff".encode("utf-8")
            header_buffer = io.StringIO()
            header_writer = csv.writer(header_buffer, lineterminator="\r\n")
            header_writer.writerow(columns)
            yield header_buffer.getvalue().encode("utf-8")
            row_buffer = io.StringIO()
            row_writer = csv.writer(row_buffer, lineterminator="\r\n")
            with Database(settings.output_dir) as stream_db:
                for item in _iter_export_items(stream_db, round_id, filters, sort=sort, order=order):
                    row_buffer.seek(0)
                    row_buffer.truncate(0)
                    row_writer.writerow(
                        [_export_value(item, header) for header in columns]
                    )
                    yield row_buffer.getvalue().encode("utf-8")

        return StreamingResponse(
            generate_csv(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    filename = f"codata_round_{round_id}_{suffix}_{scope}.xlsx"
    return _xlsx_response(
        _iter_export_items(db, round_id, filters, sort=sort, order=order),
        filename,
        columns,
    )


@app.get("/api/creators/export")
def export_all_creators(
    http_request: Request,
    export_format: str = Query("xlsx", alias="format", pattern="^(csv|xlsx)$"),
    scope: str = Query("filtered", pattern="^(filtered|all)$"),
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    tier: str | None = None,
    direction: str | None = None,
    source: str | None = None,
    source_mode: str = Query("any", pattern="^(any|all)$"),
    label: str | None = None,
    owner: str | None = None,
    cooperation: str | None = None,
    cooperation_stale_days: int | None = Query(None, ge=1, le=365),
    min_fans: int | None = Query(None, ge=0),
    max_fans: int | None = Query(None, ge=0),
    only_unenriched: bool = False,
    needs_action: bool = False,
    sort: str = "fans",
    order: str = "desc",
    db: Database = Depends(get_db),
) -> Response:
    if scope == "all":
        platform = None
        search = None
        status = None
        tier = None
        direction = None
        source = None
        source_mode = "any"
        label = None
        owner = None
        cooperation = None
        cooperation_stale_days = None
        min_fans = None
        max_fans = None
        only_unenriched = False
        needs_action = False
    actor = require_user(http_request)
    columns = _creator_export_columns(actor)
    filters = {
        "platform": platform,
        "search": search,
        **_all_creator_filters(
            status, tier, direction, source, cooperation, cooperation_stale_days
        ),
        "source_mode": source_mode,
        "labels": _csv(label),
        "owner": _validated_owner_filter(owner),
        "min_fans": min_fans,
        "max_fans": max_fans,
        "only_unenriched": only_unenriched,
        "needs_action": needs_action,
        "action_actor_id": int(actor["id"]),
    }
    suffix = re.sub(r"[^A-Za-z0-9_-]+", "_", platform or "all")[:40]
    if export_format == "csv":
        filename = f"codata_all_{suffix}_{scope}.csv"

        def generate_csv() -> Generator[bytes, None, None]:
            yield "\ufeff".encode("utf-8")
            header_buffer = io.StringIO()
            header_writer = csv.writer(header_buffer, lineterminator="\r\n")
            header_writer.writerow(columns)
            yield header_buffer.getvalue().encode("utf-8")
            row_buffer = io.StringIO()
            row_writer = csv.writer(row_buffer, lineterminator="\r\n")
            with Database(settings.output_dir) as stream_db:
                for item in _iter_export_items(stream_db, None, filters, sort=sort, order=order):
                    row_buffer.seek(0)
                    row_buffer.truncate(0)
                    row_writer.writerow(
                        [_export_value(item, header) for header in columns]
                    )
                    yield row_buffer.getvalue().encode("utf-8")

        return StreamingResponse(
            generate_csv(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    filename = f"codata_all_{suffix}_{scope}.xlsx"
    return _xlsx_response(
        _iter_export_items(db, None, filters, sort=sort, order=order),
        filename,
        columns,
    )


@app.get("/api/keywords")
def list_keywords(
    actor: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    return db.list_keywords()


@app.post("/api/keywords")
def create_keyword(
    request: KeywordCreateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_collector(http_request)
    keyword_id = db.ensure_keyword(request.word, request.category)
    if not request.enabled:
        db.update_keyword(keyword_id, enabled=False)
    db.audit(
        actor["id"],
        "keyword.created",
        str(keyword_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"word": request.word, "category": request.category},
    )
    return {"id": keyword_id}


@app.patch("/api/keywords/{keyword_id}")
def update_keyword(
    keyword_id: int,
    request: KeywordUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_keyword(keyword_id):
        raise HTTPException(404, "关键词不存在")
    actor = require_collector(http_request)
    db.update_keyword(keyword_id, category=request.category, enabled=request.enabled)
    db.audit(
        actor["id"],
        "keyword.updated",
        str(keyword_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"category": request.category, "enabled": request.enabled},
    )
    return {"ok": True}


@app.delete("/api/keywords/{keyword_id}")
def delete_keyword(
    keyword_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_keyword(keyword_id):
        raise HTTPException(404, "关键词不存在")
    actor = require_collector(http_request)
    try:
        db.delete_keyword(keyword_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "keyword.deleted",
        str(keyword_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"ok": True}


@app.get("/api/counts")
def counts_endpoint(db: Database = Depends(get_db)) -> dict[str, int]:
    counts = db.counts()
    if not _round_names_visible():
        counts.update({"rounds": 0, "keywords": 0, "creator_rounds": 0})
    return counts


@app.get("/api/dashboard/queue")
def dashboard_queue(
    http_request: Request,
    round_id: int | None = None,
    scope: str = "all",
    sort: str = "potential",
    include_others: bool = False,
    limit: int = Query(6, ge=1, le=20),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if scope not in {"all", "pending", "unclaimed"}:
        raise HTTPException(400, "scope 参数无效")
    if sort not in {"potential", "ratio", "updated"}:
        raise HTTPException(400, "sort 参数无效")
    actor = require_user(http_request)
    result = db.action_queue(
        actor_id=int(actor["id"]),
        is_admin=actor.get("role") == "admin",
        round_id=round_id,
        scope=scope,
        sort=sort,
        limit=limit,
        include_others=include_others,
    )
    return {
        "counts": result["counts"],
        "items": [_queue_item(row) for row in result["items"]],
    }


@app.get("/api/dashboard/activity")
def dashboard_activity(
    days: int = Query(365, ge=30, le=730),
    tz_offset: int = Query(480, ge=-720, le=840),
    round_id: int | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None and not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    return db.activity_calendar(days, tz_offset, round_id=round_id)


@app.get("/api/dashboard/efficiency")
def dashboard_efficiency(
    limit: int = Query(6, ge=1, le=20),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    result = db.round_efficiency(limit)
    items = [_efficiency_item(row) for row in result["items"]]
    totals = result["totals"]
    if not _round_names_visible():
        for item in items:
            item.pop("cost", None)
        totals.pop("cost", None)
    return {"items": items, "totals": totals}


@app.get("/api/dashboard")
def dashboard(
    round_id: int | None = None,
    stale_days: int = Query(7, ge=1, le=365),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _round_names_visible():
        round_id = None
    counts = db.counts()
    if not _round_names_visible():
        counts.update({"rounds": 0, "keywords": 0, "creator_rounds": 0})
    payload: dict[str, Any] = {"counts": counts}
    if round_id is None:
        breakdown = db.dashboard_breakdown(None, stale_days=stale_days)
        metrics = breakdown["metrics"]
        metrics["cost"] = db.sum_round_cost(None)
        if not _round_names_visible():
            metrics.pop("cost", None)
        payload.update(
            {
                "round": None,
                "tier_counts": breakdown["tier_counts"],
                "status_counts": breakdown["status_counts"],
                "cooperation_counts": breakdown["cooperation_counts"],
                "cooperation_metrics": breakdown["cooperation_metrics"],
                "cooperation_stale_days": breakdown["cooperation_stale_days"],
                "metrics": metrics,
                "lead_metrics": db.lead_metrics(),
            }
        )
        return payload
    if not db.get_round(round_id):
        raise HTTPException(404, "轮次不存在")
    round_payload = _round_payload(db, round_id)
    breakdown = db.dashboard_breakdown(round_id, stale_days=stale_days)
    metrics = breakdown["metrics"]
    metrics["cost"] = int(round_payload.get("summary", {}).get("cost", 0))
    payload.update(
        {
            "round": round_payload,
            "tier_counts": breakdown["tier_counts"],
            "status_counts": breakdown["status_counts"],
            "cooperation_counts": breakdown["cooperation_counts"],
            "cooperation_metrics": breakdown["cooperation_metrics"],
            "cooperation_stale_days": breakdown["cooperation_stale_days"],
            "metrics": metrics,
            "lead_metrics": db.lead_metrics(round_id),
        }
    )
    return payload


if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


@app.get("/{full_path:path}")
def spa(full_path: str = "") -> Response:
    if full_path.startswith("api/"):
        raise HTTPException(404, "Not found")
    index = FRONTEND_DIST / "index.html"
    if not index.exists():
        return PlainTextResponse(
            "React frontend is not built. Run: cd frontend && npm install && npm run build",
            status_code=503,
        )
    dist_root = FRONTEND_DIST.resolve()
    candidate = (dist_root / full_path).resolve()
    if full_path and candidate.is_file() and candidate.is_relative_to(dist_root):
        return FileResponse(candidate)
    return FileResponse(index)


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(prog="codata-web", description="Co-data React panel + API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    args, _ = parser.parse_known_args()
    lock_path = settings.output_dir / ".codata-web.lock"
    lock_path.write_text(
        json.dumps(
            {"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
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
        lock_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
