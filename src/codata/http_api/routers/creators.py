from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    BatchClaimRequest,
    BatchUpdateRequest,
    CreatorAssignRequest,
    Database,
    Depends,
    HTTPException,
    Query,
    Request,
    STATUS_CODES,
    UpdateCreatorRequest,
    _all_creator_filters,
    _client_ip,
    _creator_dict,
    _csv,
    _detail_payload,
    _ensure_creator_exists,
    _round_names_visible,
    _validated_cooperation_filters,
    _validated_cooperation_status,
    _validated_owner_filter,
    _validated_status,
    _validated_statuses,
    get_db,
    is_visible_platform,
    normalize_status,
    require_user,
    sqlite3,
)

router = APIRouter()


@router.get("/api/creators")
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
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    if platform and not is_visible_platform(platform):
        raise HTTPException(400, "达人库仅支持小红书和抖音")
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

@router.get("/api/creators/owners")
def creator_owners(db: Database = Depends(get_db)) -> list[dict[str, Any]]:
    return db.creator_owner_options()

@router.get("/api/creators/facets")
def all_creator_facets(
    round_id: int | None = None,
    platform: str | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    if platform and not is_visible_platform(platform):
        raise HTTPException(400, "达人库仅支持小红书和抖音")
    result = db.creator_facets(round_id, platform=platform)
    if not _round_names_visible():
        result["sources"] = []
        result["labels"] = []
    return result

@router.get("/api/rounds/{round_id}/creators")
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
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    if platform and not is_visible_platform(platform):
        raise HTTPException(400, "达人库仅支持小红书和抖音")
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

@router.get("/api/rounds/{round_id}/creators/{platform}/{user_id}")
def get_creator(
    round_id: int,
    platform: str,
    user_id: str,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return _detail_payload(db, round_id, platform, user_id)

@router.patch("/api/rounds/{round_id}/creators/{platform}/{user_id}")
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

@router.post("/api/rounds/{round_id}/creators/batch")
def batch_update(
    round_id: int,
    request: BatchUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    if any(not is_visible_platform(item.platform) for item in request.items):
        raise HTTPException(400, "达人库仅支持小红书和抖音")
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

@router.post("/api/rounds/{round_id}/creators/{platform}/{user_id}/claim")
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

@router.post("/api/rounds/{round_id}/creators/{platform}/{user_id}/release")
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

@router.post("/api/rounds/{round_id}/creators/{platform}/{user_id}/assign")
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

@router.post("/api/rounds/{round_id}/creators/claim")
def batch_claim_creators(
    round_id: int,
    request: BatchClaimRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    if any(not is_visible_platform(item.platform) for item in request.items):
        raise HTTPException(400, "达人库仅支持小红书和抖音")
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
