from __future__ import annotations

from fastapi import APIRouter
from ...email_worker import WORKER_STALE_SECONDS
from ..common import (
    Any,
    Database,
    Depends,
    EmailOutboxSendRequest,
    EmailRetryRequest,
    EmailUnknownResolveRequest,
    HTMLResponse,
    HTTPException,
    Query,
    Request,
    _campaign_for_actor,
    _client_ip,
    _email_account_for_actor,
    _enforce_action_limit,
    _template_for_actor,
    _unsubscribe_page,
    _validate_email_template,
    datetime,
    get_db,
    is_visible_platform,
    json,
    require_email_sender,
    settings,
    timezone,
    valid_public_url,
)

router = APIRouter()


@router.get("/api/email/outbox")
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
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    if platform and not is_visible_platform(platform):
        raise HTTPException(400, "邮件库仅支持小红书和抖音")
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
        can_manage = bool(
            actor.get("role") == "admin"
            or int(item.get("campaign_created_by") or 0) == int(actor["id"])
        )
        item["can_manage"] = can_manage
        if not can_manage:
            item["campaign_name"] = ""
            item["campaign_created_by"] = 0
            item["paused_reason"] = ""
            item["error_message"] = ""
    return result

@router.post("/api/email/outbox/send")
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
    if not account.get("last_test_at"):
        raise HTTPException(400, "请先完成发件账号的 SMTP 连接测试")
    if str(account.get("last_test_error") or "").strip():
        raise HTTPException(400, "发件账号最近一次 SMTP 测试失败，请修正后重新测试")
    if str(account.get("auth_error") or "").strip():
        raise HTTPException(400, "发件账号认证失败，请先更新密码并测试")
    _enforce_action_limit(f"email-outbox-send:{actor['id']}")
    if any(not is_visible_platform(item.platform) for item in payload.recipients):
        raise HTTPException(400, "邮件发送仅支持小红书和抖音")
    if not valid_public_url(settings.public_url):
        raise HTTPException(
            400,
            "自动发件尚未就绪：请管理员在「自动发件」页面配置对外访问地址后再发送",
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

@router.post("/api/email/outbox/{recipient_id}/retry")
def retry_outbox_recipient(
    recipient_id: int,
    http_request: Request,
    payload: EmailRetryRequest | None = None,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    recipient = db.email_recipient(recipient_id)
    if not recipient or not is_visible_platform(recipient.get("creator_platform")):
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

@router.post("/api/email/outbox/{recipient_id}/resolve")
def resolve_outbox_unknown(
    recipient_id: int,
    payload: EmailUnknownResolveRequest,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    recipient = db.email_recipient(recipient_id)
    if not recipient or not is_visible_platform(recipient.get("creator_platform")):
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

@router.post("/api/email/outbox/{recipient_id}/cancel")
def cancel_outbox_recipient(
    recipient_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    recipient = db.email_recipient(recipient_id)
    if not recipient or not is_visible_platform(recipient.get("creator_platform")):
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

@router.post("/api/email/campaigns/{campaign_id}/pause")
def pause_email_campaign_route(
    campaign_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件活动不存在")
    changed = db.pause_email_campaign(campaign_id, "用户手动暂停")
    if not changed:
        raise HTTPException(400, "当前活动状态不能暂停")
    db.audit(
        actor["id"],
        "email.campaign_paused",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"paused": True}

@router.post("/api/email/campaigns/{campaign_id}/resume")
def resume_email_campaign_route(
    campaign_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _campaign_for_actor(db, campaign_id, actor):
        raise HTTPException(404, "发件活动不存在")
    if not valid_public_url(settings.public_url):
        raise HTTPException(
            400,
            "自动发件尚未就绪：请管理员在「自动发件」页面配置对外访问地址后再恢复活动",
        )
    campaign_row = db._conn.execute(
        "SELECT account_id FROM email_campaigns WHERE id = ?", (int(campaign_id),)
    ).fetchone()
    if campaign_row:
        account_row = db.get_email_account(int(campaign_row["account_id"]))
        if account_row and (
            not account_row.get("last_test_at")
            or str(account_row.get("last_test_error") or "").strip()
        ):
            raise HTTPException(
                400,
                "发件账号连接配置已变更或尚未通过测试，请先发送测试成功后恢复",
            )
    try:
        changed = db.resume_email_campaign(campaign_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not changed:
        raise HTTPException(400, "当前活动状态不能恢复")
    db.audit(
        actor["id"],
        "email.campaign_resumed",
        f"email_campaign:{campaign_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"resumed": True}

@router.get("/api/email/worker-status")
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
            stale = (
                datetime.now(timezone.utc) - stamp
            ).total_seconds() > WORKER_STALE_SECONDS
        except ValueError:
            stale = True
    state.pop("owner", None)
    public_url_configured = valid_public_url(settings.public_url)
    if not public_url_configured:
        worker_state = "waiting_for_public_url"
    elif stale:
        worker_state = "stale"
    elif str(state.get("last_error") or "").strip():
        worker_state = "error"
    else:
        worker_state = "running"
    return {
        **state,
        "stale": stale,
        "public_url_configured": public_url_configured,
        "state": worker_state,
    }


def _email_unsubscribe(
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


@router.get("/api/email/unsubscribe", operation_id="email_unsubscribe_preview")
def email_unsubscribe_preview(
    request: Request,
    token: str = "",
    db: Database = Depends(get_db),
) -> HTMLResponse:
    return _email_unsubscribe(request, token, db)


@router.post("/api/email/unsubscribe", operation_id="email_unsubscribe_confirm")
def email_unsubscribe_confirm(
    request: Request,
    token: str = "",
    db: Database = Depends(get_db),
) -> HTMLResponse:
    return _email_unsubscribe(request, token, db)
