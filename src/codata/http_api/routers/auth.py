from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    ChangePasswordRequest,
    Database,
    Depends,
    HTTPException,
    LoginRequest,
    Request,
    Response,
    SCHEMA_VERSION,
    SESSION_COOKIE,
    _clear_session_cookie,
    _client_ip,
    _public_user,
    _secure_request,
    _set_session_cookie,
    get_db,
    hash_password,
    hash_session_token,
    login_limiter,
    new_csrf_token,
    new_session_token,
    normalize_username,
    session_expiry,
    settings,
    sqlite3,
    validate_password,
    verify_dummy_password,
    verify_password,
)

router = APIRouter()


@router.get("/api/health")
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

@router.post("/api/auth/login")
def auth_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    username = normalize_username(payload.username)
    ip = _client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    keys = [f"ip:{ip}", f"user:{username}", f"user:{username}:{ip}"]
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

@router.get("/api/auth/me")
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

@router.post("/api/auth/logout")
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

@router.post("/api/auth/change-password")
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
