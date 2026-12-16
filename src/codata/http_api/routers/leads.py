from __future__ import annotations

from fastapi import APIRouter
from ...persistence.leads import LeadConflictError
from ..common import (
    Any,
    Database,
    Depends,
    HTTPException,
    LeadAssignRequest,
    LeadBulkRequest,
    LeadConvertRequest,
    LeadCreateRequest,
    LeadIdentityMismatch,
    LeadUpdateRequest,
    LeadVerifyRequest,
    PlatformConfigError,
    Query,
    Request,
    _check_owner_change,
    _checked_raw_json,
    _client_ip,
    _csv,
    _enforce_action_limit,
    _ensure_lead_owner,
    _lead_detail,
    _lead_dict,
    _lead_identifiable,
    _public_error,
    _round_names_visible,
    _validate_lead_status,
    _validate_owner,
    _validated_lead_statuses,
    _validated_owner_filter,
    convert_lead,
    get_db,
    is_visible_platform,
    match_lead_against_creators,
    normalize_lead_source,
    require_lead_converter,
    require_lead_editor,
    settings,
    verify_lead_identity,
)

router = APIRouter()


def _require_visible_platform(platform: str | None) -> str:
    value = str(platform or "").strip().lower()
    if not is_visible_platform(value):
        raise HTTPException(400, "线索库仅支持小红书和抖音")
    return value


def _visible_lead_or_404(db: Database, lead_id: int) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead or not is_visible_platform(lead.get("platform")):
        raise HTTPException(404, "线索不存在")
    return lead


@router.get("/api/leads")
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
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    if platform:
        platform = _require_visible_platform(platform)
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

@router.get("/api/leads/facets")
def lead_facets(
    round_id: int | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    result = db.lead_facets(round_id)
    if not _round_names_visible():
        result["rounds"] = []
    return result

@router.get("/api/leads/owners")
def lead_owners(db: Database = Depends(get_db)) -> list[dict[str, Any]]:
    return db.lead_owner_options()

@router.post("/api/leads")
def create_lead(
    payload: LeadCreateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    platform_value = _require_visible_platform(payload.platform)
    if not _lead_identifiable(
        payload.nickname, payload.account_id, payload.platform_handle, payload.profile_url
    ):
        raise HTTPException(400, "昵称、平台账号、用户 ID 或主页链接至少填写一项")
    if payload.source_round_id is not None:
        source_round = db.get_round(payload.source_round_id)
        if not source_round or not is_visible_platform(source_round.get("platform")):
            raise HTTPException(400, "来源轮次不存在")
        if str(source_round.get("platform") or "") != platform_value:
            raise HTTPException(400, "来源轮次平台与线索平台不一致")
    _validate_owner(db, payload.owner_user_id)
    _check_owner_change(actor, payload.owner_user_id)
    owner_id = payload.owner_user_id if payload.owner_user_id is not None else actor["id"]
    lead_id, created, revived = db.create_lead_dedup(
        platform=platform_value,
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
                match_error = _public_error(exc)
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

@router.post("/api/leads/bulk")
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
            item_platform = str(item.platform or "").strip().lower()
            if not is_visible_platform(item_platform):
                raise ValueError("仅支持小红书和抖音")
            if not _lead_identifiable(
                item.nickname, item.account_id, item.platform_handle, item.profile_url
            ):
                raise ValueError("昵称、平台账号、用户 ID 或主页链接至少填写一项")
            if item.source_round_id is not None:
                source_round = db.get_round(item.source_round_id)
                if not source_round or not is_visible_platform(source_round.get("platform")):
                    raise ValueError("来源轮次不存在")
                if str(source_round.get("platform") or "") != item_platform:
                    raise ValueError("来源轮次平台与线索平台不一致")
            _validate_owner(db, item.owner_user_id)
            _check_owner_change(actor, item.owner_user_id)
            lead_id, is_new, is_revived = db.create_lead_dedup(
                platform=item_platform,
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

@router.get("/api/leads/identity-health")
def lead_identity_health(db: Database = Depends(get_db)) -> dict[str, Any]:
    return db.lead_identity_health()

@router.get("/api/leads/{lead_id}")
def get_lead(lead_id: int, db: Database = Depends(get_db)) -> dict[str, Any]:
    _visible_lead_or_404(db, lead_id)
    return _lead_detail(db, lead_id)

@router.patch("/api/leads/{lead_id}")
def update_lead(
    lead_id: int,
    payload: LeadUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    lead = _visible_lead_or_404(db, lead_id)
    _ensure_lead_owner(lead, actor, "修改")
    if lead.get("status") == "converted":
        raise HTTPException(400, "已转达人的线索不可修改")
    changes = payload.model_dump(
        exclude_unset=True, exclude={"expected_updated_at"}
    )
    expected_updated_at = payload.expected_updated_at
    merged = {**lead, **changes}
    if not _lead_identifiable(
        merged.get("nickname"),
        merged.get("account_id"),
        merged.get("platform_handle"),
        merged.get("profile_url"),
    ):
        raise HTTPException(400, "昵称、平台账号、用户 ID 或主页链接至少保留一项")
    target_platform = str(
        changes.get("platform", lead.get("platform")) or ""
    ).strip().lower()
    source_round_id = changes.get("source_round_id", lead.get("source_round_id"))
    if source_round_id is not None:
        source_round = db.get_round(int(source_round_id))
        if not source_round or not is_visible_platform(source_round.get("platform")):
            raise HTTPException(400, "来源轮次不存在")
        if str(source_round.get("platform") or "") != target_platform:
            raise HTTPException(400, "来源轮次平台与线索平台不一致")
    if "owner_user_id" in changes:
        _validate_owner(db, changes["owner_user_id"])
        _check_owner_change(actor, changes["owner_user_id"])
    if "status" in changes:
        status = _validate_lead_status(changes["status"])
        if status == "converted":
            raise HTTPException(400, "请使用线索转换接口")
        changes["status"] = status
    if "platform" in changes:
        changes["platform"] = _require_visible_platform(changes["platform"])
    if "source" in changes:
        changes["source"] = normalize_lead_source(changes["source"])
    try:
        db.update_lead(
            lead_id,
            expected_updated_at=expected_updated_at,
            **changes,
        )
    except LeadConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    match_error = ""
    if {"account_id", "platform_handle", "profile_url", "platform"} & set(changes) and getattr(
        settings, "lead_match_enabled", True
    ):
        try:
            match_lead_against_creators(db, lead_id, actor_id=actor["id"])
        except Exception as exc:
            match_error = _public_error(exc)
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

@router.post("/api/leads/{lead_id}/assign")
def assign_lead(
    lead_id: int,
    payload: LeadAssignRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    lead = _visible_lead_or_404(db, lead_id)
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

@router.post("/api/leads/{lead_id}/match")
def match_lead_endpoint(
    lead_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_editor),
) -> dict[str, Any]:
    lead = _visible_lead_or_404(db, lead_id)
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

@router.post("/api/leads/{lead_id}/verify")
def verify_lead_endpoint(
    lead_id: int,
    payload: LeadVerifyRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_converter),
) -> dict[str, Any]:
    lead = _visible_lead_or_404(db, lead_id)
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

@router.post("/api/leads/{lead_id}/convert")
def convert_lead_endpoint(
    lead_id: int,
    payload: LeadConvertRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_lead_converter),
) -> dict[str, Any]:
    lead = _visible_lead_or_404(db, lead_id)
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
