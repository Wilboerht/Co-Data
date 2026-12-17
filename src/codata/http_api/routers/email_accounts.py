from __future__ import annotations

from fastapi import APIRouter
from ...email_sender import validate_from_identity
from ..common import (
    Any,
    CreatorEmailCreateRequest,
    Database,
    Depends,
    EmailAccountCreateRequest,
    EmailAccountTestRequest,
    EmailAccountUpdateRequest,
    EmailKeyError,
    EmailSendError,
    HTTPException,
    Request,
    _account_password,
    _account_policy,
    _client_ip,
    _email_account_for_actor,
    _email_account_payload,
    _enforce_action_limit,
    _plaintext_smtp_allowed,
    _require_email_account_manager,
    encrypt_secret,
    get_db,
    get_smtp_credential,
    is_visible_platform,
    key_fingerprint,
    require_email_sender,
    test_smtp,
    validate_microsoft_oauth_account,
)

router = APIRouter()


@router.get("/api/email/accounts")
def list_email_accounts(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    rows = db.list_email_accounts(int(actor["id"]))
    return {"items": [_email_account_payload(row, actor) for row in rows]}

@router.post("/api/email/accounts")
def create_email_account(
    payload: EmailAccountCreateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _enforce_action_limit(f"email-account-create:{actor['id']}")
    scope = payload.scope.strip().lower() or "personal"
    if (
        payload.security.strip().lower() == "none"
        and not _plaintext_smtp_allowed()
    ):
        raise HTTPException(400, "未启用明文 SMTP，请使用 SSL 或 STARTTLS")
    if scope == "shared" and actor.get("role") != "admin":
        raise HTTPException(403, "只有管理员可以创建共享发件账号")
    data = payload.model_dump()
    if not str(data.get("username") or "").strip():
        data["username"] = str(data.get("from_email") or "").strip()
    try:
        validate_microsoft_oauth_account(data)
        validate_from_identity(data)
    except EmailSendError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        token = encrypt_secret(payload.password)
    except EmailKeyError as exc:
        raise HTTPException(400, "邮件加密密钥不可用，请联系管理员") from exc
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
            username=data["username"],
            password_encrypted=token,
            key_fingerprint=key_fingerprint() or "",
            daily_limit=payload.daily_limit,
            auth_method=payload.auth_method,
            oauth_tenant_id=payload.oauth_tenant_id,
            oauth_client_id=payload.oauth_client_id,
            min_interval_seconds=payload.min_interval_seconds,
            sender_title=payload.sender_title,
            sender_wechat=payload.sender_wechat,
            sender_contact_name=payload.sender_contact_name,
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

@router.patch("/api/email/accounts/{account_id}")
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
        "sender_contact_name",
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
        validate_from_identity({**row, **fields})
    except EmailSendError as exc:
        raise HTTPException(400, str(exc)) from exc
    if payload.password:
        try:
            fields["password_encrypted"] = encrypt_secret(payload.password)
        except EmailKeyError as exc:
            raise HTTPException(400, "邮件加密密钥不可用，请联系管理员") from exc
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

@router.delete("/api/email/accounts/{account_id}")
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

@router.post("/api/email/accounts/{account_id}/test")
def test_email_account(
    account_id: int,
    payload: EmailAccountTestRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _enforce_action_limit(f"email-test:{actor['id']}")
    row = _email_account_for_actor(db, account_id, actor)
    if not row:
        raise HTTPException(404, "发件账号不存在")
    if not bool(row.get("enabled")):
        raise HTTPException(400, "发件账号已停用")
    can_manage = bool(
        actor.get("role") == "admin"
        or (
            row.get("scope") != "shared"
            and int(row.get("owner_user_id") or 0) == int(actor["id"])
        )
    )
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
        message = str(exc)
        if can_manage:
            db.mark_email_account_test(account_id, message)
            if getattr(exc, "kind", "") == "auth":
                db.mark_email_account_auth_failed(account_id, message)
        db.audit(
            actor["id"],
            "email.account_tested",
            f"email_account:{account_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"ok": False},
        )
        raise HTTPException(400, str(exc)) from exc
    if can_manage:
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

@router.get("/api/creators/{platform}/{user_id}/emails")
def list_creator_emails(
    platform: str,
    user_id: str,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not is_visible_platform(platform):
        raise HTTPException(404, "达人不存在")
    return {"items": db.creator_emails(platform, user_id)}

@router.post("/api/creators/{platform}/{user_id}/emails")
def add_creator_email(
    platform: str,
    user_id: str,
    payload: CreatorEmailCreateRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not is_visible_platform(platform):
        raise HTTPException(404, "达人不存在")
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

@router.post("/api/email/accounts/{account_id}/resume-paused")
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
        raise HTTPException(400, "发件账号已停用，请先启用后再恢复活动")
    if not account.get("last_test_at") or str(
        account.get("last_test_error") or ""
    ).strip():
        raise HTTPException(400, "发件账号连接配置已变更或尚未通过测试，请先发送测试成功后恢复")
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
