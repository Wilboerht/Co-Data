from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    HTTPException,
    Request,
    _client_ip,
    get_db,
    require_email_sender,
)

router = APIRouter()


@router.delete("/api/email/creator-emails/{email_id}")
def delete_creator_email(
    email_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.delete_creator_email(email_id)
    if not row:
        raise HTTPException(404, "达人邮箱不存在")
    db.audit(
        actor["id"],
        "creator.email_deleted",
        f"{row['platform']}:{row['user_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"email_id": email_id},
    )
    return {"deleted": True}

@router.post("/api/email/creator-emails/{email_id}/primary")
def set_primary_creator_email(
    email_id: int,
    http_request: Request,
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.set_primary_creator_email(email_id)
    if not row:
        raise HTTPException(404, "达人邮箱不存在")
    db.audit(
        actor["id"],
        "creator.email_primary",
        f"{row['platform']}:{row['user_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"email_id": email_id},
    )
    return row
