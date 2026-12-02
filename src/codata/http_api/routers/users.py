from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    HTTPException,
    ROLES,
    Request,
    UserCreateRequest,
    UserResetPasswordRequest,
    UserUpdateRequest,
    _client_ip,
    _public_user,
    get_db,
    hash_password,
    require_admin,
    validate_password,
    validate_username,
)

router = APIRouter()


@router.get("/api/users")
def list_users(
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    return [_public_user(user) for user in db.list_users()]

@router.post("/api/users")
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

@router.patch("/api/users/{user_id}")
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

@router.post("/api/users/{user_id}/reset-password")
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

@router.post("/api/users/{user_id}/revoke-sessions")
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
