from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    Database,
    Depends,
    EmailSignatureUpdateRequest,
    File,
    FileResponse,
    HTTPException,
    Request,
    UploadFile,
    _client_ip,
    _detect_logo_type,
    _email_asset_root,
    _signature_payload,
    _validate_signature_payload,
    compose_email_bodies,
    get_db,
    quote,
    re,
    require_admin,
    require_email_sender,
    settings,
    signature_logo_url,
    uuid,
)

router = APIRouter()


@router.get("/api/email/signature")
def get_email_signature(
    actor: dict[str, Any] = Depends(require_email_sender),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return _signature_payload(db.get_email_signature(), actor)

@router.put("/api/email/signature")
def update_email_signature(
    payload: EmailSignatureUpdateRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    fields = _validate_signature_payload(payload)
    row = db.update_email_signature(updated_by=int(admin["id"]), **fields)
    db.audit(
        admin["id"],
        "email.signature_updated",
        "email_signature:1",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"enabled": fields["enabled"]},
    )
    return _signature_payload(row, admin)

@router.delete("/api/email/signature/logo")
def delete_email_signature_logo(
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    row = db.get_email_signature()
    old = str(row.get("logo_path") or "")
    row = db.clear_email_signature_logo(updated_by=int(admin["id"]))
    if old:
        path = _email_asset_root() / old
        try:
            path.relative_to(_email_asset_root())
            path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    db.audit(admin["id"], "email.signature_logo_deleted", "email_signature:1")
    return _signature_payload(row, admin)

@router.get("/api/email/signature/logo")
def get_email_signature_logo(db: Database = Depends(get_db)) -> FileResponse:
    row = db.get_email_signature()
    filename = str(row.get("logo_path") or "")
    if not re.match(r"^[a-f0-9]{32}\.(png|jpg|webp)$", filename):
        raise HTTPException(404, "Logo 不存在")
    path = _email_asset_root() / filename
    try:
        path.relative_to(_email_asset_root())
    except ValueError as exc:
        raise HTTPException(404, "Logo 不存在") from exc
    if not path.is_file():
        raise HTTPException(404, "Logo 不存在")
    return FileResponse(
        path,
        media_type=str(row.get("logo_content_type") or "application/octet-stream"),
        headers={"Cache-Control": "public, max-age=86400"},
    )

@router.post("/api/email/signature/preview")
def preview_email_signature(
    payload: EmailSignatureUpdateRequest,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    fields = _validate_signature_payload(payload)
    saved = db.get_email_signature()
    preview_sig = {**saved, **fields, "enabled": True}
    logo_url = signature_logo_url(preview_sig, settings.public_url)
    if not logo_url and saved.get("logo_path"):
        logo_url = f"/api/email/signature/logo?v={quote(str(saved.get('updated_at') or ''), safe='')}"
    unsubscribe_url = (
        f"{settings.public_url.rstrip('/')}/api/email/unsubscribe?token=preview"
        if settings.public_url
        else ""
    )
    text, html_body = compose_email_bodies(
        body="你好，这是一封预览邮件。\n\n这里会显示你的邮件正文。",
        signature=preview_sig,
        public_url=settings.public_url,
        unsubscribe_url=unsubscribe_url,
        contact=str(saved.get("contact_email") or ""),
        logo_url=logo_url,
    )
    return {"html": html_body or "", "text": text}


@router.post("/api/email/signature/logo")
async def upload_email_signature_logo(
    file: UploadFile = File(...),
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read(settings.email_asset_max_bytes + 1)
    if not data:
        raise HTTPException(400, "Logo 文件为空")
    if len(data) > settings.email_asset_max_bytes:
        raise HTTPException(413, "Logo 文件过大")
    ext, content_type = _detect_logo_type(data)
    root = _email_asset_root()
    root.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    target = root / filename
    target.write_bytes(data)
    old = str(db.get_email_signature().get("logo_path") or "")
    row = db.set_email_signature_logo(
        logo_path=filename,
        logo_content_type=content_type,
        updated_by=int(admin["id"]),
    )
    if old and old != filename:
        old_path = root / old
        try:
            old_path.relative_to(root)
            old_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    db.audit(
        admin["id"],
        "email.signature_logo_uploaded",
        "email_signature:1",
        details={"bytes": len(data), "content_type": content_type},
    )
    return _signature_payload(row, admin)
