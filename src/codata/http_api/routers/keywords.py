from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    HTTPException,
    KeywordCreateRequest,
    KeywordUpdateRequest,
    Request,
    _client_ip,
    get_db,
    require_collector,
)

router = APIRouter()


@router.get("/api/keywords")
def list_keywords(
    actor: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    return db.list_keywords()

@router.post("/api/keywords")
def create_keyword(
    request: KeywordCreateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_collector(http_request)
    keyword_id = db.ensure_keyword(request.word, request.category)
    if not request.enabled:
        db.update_keyword(keyword_id, enabled=False)
    db.audit(
        actor["id"],
        "keyword.created",
        str(keyword_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"word": request.word, "category": request.category},
    )
    return {"id": keyword_id}

@router.patch("/api/keywords/{keyword_id}")
def update_keyword(
    keyword_id: int,
    request: KeywordUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_keyword(keyword_id):
        raise HTTPException(404, "关键词不存在")
    actor = require_collector(http_request)
    db.update_keyword(keyword_id, category=request.category, enabled=request.enabled)
    db.audit(
        actor["id"],
        "keyword.updated",
        str(keyword_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"category": request.category, "enabled": request.enabled},
    )
    return {"ok": True}

@router.delete("/api/keywords/{keyword_id}")
def delete_keyword(
    keyword_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_keyword(keyword_id):
        raise HTTPException(404, "关键词不存在")
    actor = require_collector(http_request)
    try:
        db.delete_keyword(keyword_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        actor["id"],
        "keyword.deleted",
        str(keyword_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"ok": True}
