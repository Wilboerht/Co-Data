from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    EmailSuppressionCreateRequest,
    HTTPException,
    Request,
    _client_ip,
    get_db,
    require_admin,
)

router = APIRouter()


@router.get("/api/email/suppressions")
def list_email_suppressions(
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return {"items": db.email_suppressions()}

@router.post("/api/email/suppressions")
def add_email_suppression(
    payload: EmailSuppressionCreateRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        item = db.add_email_suppression(
            payload.email,
            reason=payload.reason,
            source="manual",
            created_by=int(admin["id"]),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "email.suppression_added",
        payload.email,
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return item

@router.delete("/api/email/suppressions/{suppression_id}")
def delete_email_suppression(
    suppression_id: int,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not db.delete_email_suppression(suppression_id):
        raise HTTPException(404, "退订记录不存在")
    db.audit(
        admin["id"],
        "email.suppression_deleted",
        str(suppression_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    return {"deleted": True}
