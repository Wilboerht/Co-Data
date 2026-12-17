from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    EmailSendError,
    EmailTemplateCreateRequest,
    EmailTemplateRecordUpdateRequest,
    EmailTemplateTestRequest,
    EmailTemplateUpdateRequest,
    HTTPException,
    Request,
    _account_password,
    _can_manage_template,
    _client_ip,
    _email_account_for_actor,
    _enforce_action_limit,
    _template_for_actor,
    _template_record_payload,
    _validate_email_template,
    compose_email_bodies,
    get_db,
    get_smtp_credential,
    normalize_email_address,
    render_template,
    require_email_sender,
    sender_context,
    settings,
)
from ...auth import LoginRateLimiter
from ...email_sender import send_plain_email

router = APIRouter()
_template_test_limiter = LoginRateLimiter(max_attempts=5, window_seconds=600)


def _enforce_template_test_limit(actor_id: int) -> None:
    key = f"email-template-test:{actor_id}"
    if _template_test_limiter.blocked(key):
        retry = _template_test_limiter.retry_after(key)
        raise HTTPException(
            429,
            "模板测试发送过于频繁，请稍后再试",
            headers={"Retry-After": str(retry or 1)},
        )
    _template_test_limiter.fail(key)


def _template_preview_context(account: dict[str, Any] | None = None) -> dict[str, Any]:
    context: dict[str, Any] = {
        "nickname": "示例达人",
        "platform": "xhs",
        "user_id": "example-user",
        "fans": "12,345",
        "profile_url": "https://www.xiaohongshu.com/user/profile/example",
        "from_name": "NIHPLOD Brand Media Department",
        "contact_name": "Jessi Zhang",
        "sender_name": "Jessi Zhang",
        "account_name": "NIHPLOD Brand Media Department",
        "sender_email": "pr@nihplod.cn",
        "sender_title": "品牌经理",
        "sender_wechat": "jessi3587",
    }
    if account:
        context.update(sender_context(account))
    return context


@router.get("/api/email/templates")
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

@router.post("/api/email/templates")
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

@router.put("/api/email/templates/{template_id}")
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

@router.delete("/api/email/templates/{template_id}")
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

@router.post("/api/email/templates/{template_id}/default")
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

@router.post("/api/email/template/preview")
def preview_email_template(
    payload: EmailTemplateUpdateRequest,
    actor: dict[str, Any] = Depends(require_email_sender),
) -> dict[str, str]:
    subject = str(payload.subject or "")
    body = str(payload.body or "")
    _validate_email_template(subject, body)
    context = _template_preview_context()
    return {
        "subject": render_template(subject, context),
        "body": render_template(body, context),
    }


@router.post("/api/email/template/test-send")
def test_send_email_template(
    payload: EmailTemplateTestRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _enforce_template_test_limit(int(actor["id"]))
    account = _email_account_for_actor(db, payload.account_id, actor)
    if not account:
        raise HTTPException(404, "发件账号不存在")
    if not bool(account.get("enabled")):
        raise HTTPException(400, "发件账号已停用")
    if not account.get("last_test_at") or str(
        account.get("last_test_error") or ""
    ).strip() or str(account.get("auth_error") or "").strip():
        raise HTTPException(400, "请先完成发件账号连接测试，再发送模板测试")
    subject = str(payload.subject or "").strip()
    body = str(payload.body or "")
    if not subject or not body.strip():
        raise HTTPException(400, "请先填写邮件主题和正文")
    _validate_email_template(subject, body)
    try:
        target = normalize_email_address(payload.to_email)
    except ValueError as exc:
        raise HTTPException(400, "测试收件邮箱格式不正确") from exc
    account_email = normalize_email_address(str(account.get("from_email") or ""))
    if actor.get("role") != "admin" and target != account_email:
        if target.rsplit("@", 1)[-1] != account_email.rsplit("@", 1)[-1]:
            raise HTTPException(
                403,
                "普通成员仅可发送测试到发件邮箱本人或同域邮箱",
            )
    if db.email_is_suppressed(target):
        raise HTTPException(400, "测试收件邮箱在退订名单中，已拒绝发送")
    context = _template_preview_context(account)
    rendered_subject = render_template(subject, context)
    rendered_body = render_template(body, context)
    signature = db.get_email_signature()
    text_body, html_body = compose_email_bodies(
        body=rendered_body,
        signature=signature,
        public_url=settings.public_url,
        unsubscribe_url="",
        contact=str(account.get("reply_to") or account.get("from_email") or ""),
    )
    try:
        credential = get_smtp_credential(account, _account_password(account))
        message_id = send_plain_email(
            account,
            credential,
            to=target,
            subject=rendered_subject,
            body=text_body,
            html_body=html_body,
        )
    except EmailSendError as exc:
        db.audit(
            actor["id"],
            "email.template_test_failed",
            f"email_account:{payload.account_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"ok": False, "to": target},
        )
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "email.template_test_sent",
        f"email_account:{payload.account_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"ok": True, "to": target, "message_id": message_id},
    )
    return {"ok": True, "sent_test": True, "to": target, "message_id": message_id}
