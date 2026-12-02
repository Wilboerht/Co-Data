from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    EmailTemplateCreateRequest,
    EmailTemplateRecordUpdateRequest,
    EmailTemplateUpdateRequest,
    HTTPException,
    Request,
    _can_manage_template,
    _client_ip,
    _template_for_actor,
    _template_record_payload,
    _validate_email_template,
    get_db,
    render_template,
    require_email_sender,
)

router = APIRouter()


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
