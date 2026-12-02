# ruff: noqa: F401,F403
from __future__ import annotations

from typing import Any, Generator

from fastapi import HTTPException
from fastapi.responses import Response
from starlette.requests import Request

from ..auth import SESSION_COOKIE
from ..db import Database
from .state import settings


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

__all__ = [name for name in globals() if not name.startswith("__")]
