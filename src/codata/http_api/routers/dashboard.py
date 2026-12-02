from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    HTTPException,
    Query,
    Request,
    _queue_item,
    _round_names_visible,
    _round_payload,
    get_db,
    is_visible_platform,
    require_user,
)

router = APIRouter()


@router.get("/api/counts")
def counts_endpoint(db: Database = Depends(get_db)) -> dict[str, int]:
    counts = db.counts()
    if not _round_names_visible():
        counts.update({"rounds": 0, "keywords": 0, "creator_rounds": 0})
    return counts

@router.get("/api/dashboard/queue")
def dashboard_queue(
    http_request: Request,
    round_id: int | None = None,
    scope: str = "all",
    sort: str = "potential",
    include_others: bool = False,
    limit: int = Query(6, ge=1, le=20),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if scope not in {"all", "pending", "unclaimed"}:
        raise HTTPException(400, "scope 参数无效")
    if sort not in {"potential", "ratio", "updated"}:
        raise HTTPException(400, "sort 参数无效")
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    actor = require_user(http_request)
    result = db.action_queue(
        actor_id=int(actor["id"]),
        is_admin=actor.get("role") == "admin",
        round_id=round_id,
        scope=scope,
        sort=sort,
        limit=limit,
        include_others=include_others,
    )
    return {
        "counts": result["counts"],
        "items": [_queue_item(row) for row in result["items"]],
    }

@router.get("/api/dashboard/activity")
def dashboard_activity(
    days: int = Query(365, ge=30, le=730),
    tz_offset: int = Query(480, ge=-720, le=840),
    round_id: int | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    return db.activity_calendar(days, tz_offset, round_id=round_id)

@router.get("/api/dashboard")
def dashboard(
    round_id: int | None = None,
    stale_days: int = Query(7, ge=1, le=365),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not _round_names_visible():
        round_id = None
    counts = db.counts()
    if not _round_names_visible():
        counts.update({"rounds": 0, "keywords": 0, "creator_rounds": 0})
    payload: dict[str, Any] = {"counts": counts}
    if round_id is None:
        breakdown = db.dashboard_breakdown(None, stale_days=stale_days)
        metrics = breakdown["metrics"]
        metrics["cost"] = db.sum_round_cost(None)
        if not _round_names_visible():
            metrics.pop("cost", None)
        payload.update(
            {
                "round": None,
                "tier_counts": breakdown["tier_counts"],
                "status_counts": breakdown["status_counts"],
                "cooperation_counts": breakdown["cooperation_counts"],
                "cooperation_metrics": breakdown["cooperation_metrics"],
                "cooperation_stale_days": breakdown["cooperation_stale_days"],
                "metrics": metrics,
                "lead_metrics": db.lead_metrics(),
            }
        )
        return payload
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    round_payload = _round_payload(db, round_id)
    breakdown = db.dashboard_breakdown(round_id, stale_days=stale_days)
    metrics = breakdown["metrics"]
    metrics["cost"] = int(round_payload.get("summary", {}).get("cost", 0))
    payload.update(
        {
            "round": round_payload,
            "tier_counts": breakdown["tier_counts"],
            "status_counts": breakdown["status_counts"],
            "cooperation_counts": breakdown["cooperation_counts"],
            "cooperation_metrics": breakdown["cooperation_metrics"],
            "cooperation_stale_days": breakdown["cooperation_stale_days"],
            "metrics": metrics,
            "lead_metrics": db.lead_metrics(round_id),
        }
    )
    return payload
