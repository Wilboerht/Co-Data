# ruff: noqa: F401,F403
from __future__ import annotations

import hmac

from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from ..auth import CSRF_HEADER, SESSION_COOKIE, hash_session_token
from ..db import Database
from .dependencies import _secure_request
from .state import _set_round_names_visibility, settings


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/login",
    "/api/auth/me",
    "/api/email/unsubscribe",
}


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
            if request.url.path == "/api/email/signature/logo":
                response.headers.setdefault("Cache-Control", "no-store")
            else:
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
