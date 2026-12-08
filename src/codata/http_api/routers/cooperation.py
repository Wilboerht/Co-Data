from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    BackgroundTask,
    COOPERATION_ATTACHMENT_CATEGORIES,
    CooperationBatchRequest,
    CooperationCaseCreateRequest,
    CooperationCaseNoteRequest,
    CooperationCaseStatusRequest,
    CooperationCaseSummaryRequest,
    CooperationCompleteRequest,
    CooperationCorrectionRequest,
    CooperationUpdateRequest,
    CooperationWorkRequest,
    Database,
    DeleteCooperationCaseRequest,
    Depends,
    File,
    FileResponse,
    Form,
    HTTPException,
    Path,
    Request,
    UploadFile,
    _attachment_root,
    _case_error,
    _client_ip,
    _cooperation_case_payload,
    _cooperation_label,
    _validate_work_payload,
    _validated_cooperation_status,
    datetime,
    get_db,
    hashlib,
    is_visible_platform,
    json,
    mimetypes,
    os,
    re,
    require_admin,
    require_user,
    settings,
    shutil,
    sqlite3,
    tempfile,
    uuid,
    zipfile,
)

router = APIRouter()


def _visible_case(db: Database, case_id: int) -> dict[str, Any]:
    detail = db.cooperation_case_detail(int(case_id))
    case = detail.get("case") if detail else None
    if not case or not is_visible_platform(case.get("platform")):
        raise HTTPException(404, "合作记录不存在")
    return detail


@router.get("/api/cooperation-cases/{case_id}")
def get_cooperation_case(
    case_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    require_user(http_request)
    _visible_case(db, case_id)
    return _cooperation_case_payload(db, case_id)

@router.post("/api/cooperation-cases")
def create_cooperation_case(
    request: CooperationCaseCreateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    if not is_visible_platform(request.platform):
        raise HTTPException(400, "仅支持小红书和抖音")
    status = None
    if request.status is not None and str(request.status).strip():
        status = _validated_cooperation_status(request.status, allow_empty=False)
    try:
        created = db.create_cooperation_case(
            request.platform,
            request.user_id,
            status,
            note=request.note,
            created_by=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.case_created",
        f"cooperation_case:{created['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"platform": request.platform, "user_id": request.user_id},
    )
    payload = _cooperation_case_payload(db, int(created["case_id"]))
    payload["created"] = created
    return payload

@router.post("/api/cooperation-cases/{case_id}/status")
def update_cooperation_case_status(
    case_id: int,
    request: CooperationCaseStatusRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    _visible_case(db, case_id)
    status = _validated_cooperation_status(request.status, allow_empty=False)
    try:
        result = db.update_cooperation_case_status(
            case_id,
            status,
            note=request.note,
            expected_updated_at=request.expected_updated_at,
            actor_user_id=int(actor["id"]),
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.status_changed",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "from": result.get("previous_status") or "",
            "to": result.get("status") or "",
            "note": bool(request.note),
        },
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload

@router.post("/api/cooperation-cases/{case_id}/complete")
def complete_cooperation_case(
    case_id: int,
    request: CooperationCompleteRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    _visible_case(db, case_id)
    works = [_validate_work_payload(item.model_dump()) for item in request.works]
    try:
        result = db.complete_cooperation_case(
            case_id,
            note=request.note,
            works=works,
            expected_updated_at=request.expected_updated_at,
            actor_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "cooperation.completed",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"works": len(works)},
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload

@router.post("/api/cooperation-cases/{case_id}/notes")
def add_cooperation_case_note(
    case_id: int,
    request: CooperationCaseNoteRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    _visible_case(db, case_id)
    try:
        result = db.add_cooperation_note(
            case_id, request.note, actor_user_id=int(actor["id"])
        )
    except ValueError as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.note_added",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload

@router.patch("/api/cooperation-cases/{case_id}")
def update_cooperation_case_summary(
    case_id: int,
    request: CooperationCaseSummaryRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    _visible_case(db, case_id)
    try:
        result = db.update_cooperation_case_summary(
            case_id,
            request.summary,
            expected_updated_at=request.expected_updated_at,
            actor_user_id=int(actor["id"]),
        )
    except ValueError as exc:
        raise _case_error(exc) from exc
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload

@router.post("/api/cooperation-cases/{case_id}/correct")
def correct_cooperation_case_status(
    case_id: int,
    request: CooperationCorrectionRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_admin(http_request)
    _visible_case(db, case_id)
    status = _validated_cooperation_status(request.status, allow_empty=False)
    try:
        result = db.correct_cooperation_status(
            case_id,
            status,
            note=request.note,
            actor_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise _case_error(exc) from exc
    db.audit(
        actor["id"],
        "cooperation.status_corrected",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"to": status, "note": request.note},
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload

@router.get("/api/cooperation-attachments/{attachment_id}")
def download_cooperation_attachment(
    attachment_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> FileResponse:
    actor = require_user(http_request)
    row = db.get_cooperation_attachment(attachment_id)
    if not row or row.get("deleted_at"):
        raise HTTPException(404, "附件不存在")
    _visible_case(db, int(row["case_id"]))
    path = (settings.output_dir / str(row["storage_key"])).resolve()
    root = settings.output_dir.resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "附件文件不存在")
    db.audit(
        actor["id"],
        "cooperation.attachment_downloaded",
        f"cooperation_case:{row['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"attachment_id": attachment_id, "name": row.get("original_name")},
    )
    return FileResponse(
        path,
        media_type=row.get("content_type") or "application/octet-stream",
        filename=row.get("original_name") or "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )

@router.delete("/api/cooperation-attachments/{attachment_id}")
def delete_cooperation_attachment(
    attachment_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    row = db.get_cooperation_attachment(attachment_id)
    if not row or row.get("deleted_at"):
        raise HTTPException(404, "附件不存在")
    _visible_case(db, int(row["case_id"]))
    if actor.get("role") != "admin" and int(row.get("uploaded_by") or 0) != int(actor["id"]):
        raise HTTPException(403, "只能删除自己上传的附件")
    try:
        result = db.delete_cooperation_attachment(
            attachment_id, actor_user_id=int(actor["id"])
        )
    except ValueError as exc:
        raise _case_error(exc) from exc
    if result.get("changed"):
        storage_key = str(row.get("storage_key") or "").strip()
        if storage_key:
            root = settings.output_dir.resolve()
            path = (settings.output_dir / storage_key).resolve()
            if path.is_relative_to(root) and path.exists():
                trash_dir = settings.output_dir / "trash"
                trash_dir.mkdir(parents=True, exist_ok=True)
                target = trash_dir / (
                    f"cooperation-attachment-{int(attachment_id)}-"
                    f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{path.name}"
                )
                try:
                    shutil.move(str(path), str(target))
                except OSError:
                    path.unlink(missing_ok=True)
    db.audit(
        actor["id"],
        "cooperation.attachment_deleted",
        f"cooperation_case:{row['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"attachment_id": attachment_id, "name": row.get("original_name")},
    )
    payload = _cooperation_case_payload(db, int(row["case_id"]))
    payload["change"] = result
    return payload

@router.post("/api/cooperation-cases/{case_id}/works")
def add_cooperation_work(
    case_id: int,
    request: CooperationWorkRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    _visible_case(db, case_id)
    work = _validate_work_payload(request.model_dump())
    try:
        result = db.add_cooperation_work(
            case_id, work, actor_user_id=int(actor["id"])
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "cooperation.work_added",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"work_id": result["id"]},
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["change"] = result
    return payload

@router.patch("/api/cooperation-works/{work_id}")
def update_cooperation_work(
    work_id: int,
    request: CooperationWorkRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    existing = db.get_cooperation_work(work_id)
    if not existing:
        raise HTTPException(404, "作品不存在")
    _visible_case(db, int(existing["case_id"]))
    work = _validate_work_payload(request.model_dump())
    try:
        result = db.update_cooperation_work(
            work_id, work, actor_user_id=int(actor["id"])
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, str(exc)) from exc
    db.audit(
        actor["id"],
        "cooperation.work_updated",
        f"cooperation_case:{existing['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"work_id": work_id},
    )
    payload = _cooperation_case_payload(db, int(existing["case_id"]))
    payload["change"] = result
    return payload

@router.delete("/api/cooperation-works/{work_id}")
def delete_cooperation_work(
    work_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    existing = db.get_cooperation_work(work_id)
    if not existing:
        raise HTTPException(404, "作品不存在")
    _visible_case(db, int(existing["case_id"]))
    result = db.delete_cooperation_work(
        work_id, actor_user_id=int(actor["id"])
    )
    db.audit(
        actor["id"],
        "cooperation.work_deleted",
        f"cooperation_case:{existing['case_id']}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"work_id": work_id},
    )
    payload = _cooperation_case_payload(db, int(existing["case_id"]))
    payload["change"] = result
    return payload

@router.get("/api/cooperation-cases/{case_id}/export")
def export_cooperation_case(
    case_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
) -> FileResponse:
    actor = require_user(http_request)
    _visible_case(db, case_id)
    payload = _cooperation_case_payload(db, case_id)
    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    temp_path = Path(temp.name)
    temp.close()
    manifest: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            case_json = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
            archive.writestr("case.json", case_json)
            manifest.append({
                "path": "case.json",
                "sha256": hashlib.sha256(case_json.encode("utf-8")).hexdigest(),
            })
            for attachment in payload["attachments"]:
                row = db.get_cooperation_attachment(int(attachment["id"]))
                if not row or row.get("deleted_at"):
                    continue
                path = (settings.output_dir / str(row["storage_key"])).resolve()
                if not path.is_relative_to(settings.output_dir.resolve()) or not path.is_file():
                    continue
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", attachment["original_name"])[:120]
                archive_name = f"attachments/{attachment['id']}_{safe_name or 'attachment'}"
                archive.write(path, archive_name)
                manifest.append({
                    "path": archive_name,
                    "sha256": attachment["sha256"],
                    "attachment_id": attachment["id"],
                    "original_name": attachment["original_name"],
                })
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2)
            archive.writestr("manifest.json", manifest_bytes)
        db.audit(
            actor["id"],
            "cooperation.evidence_exported",
            f"cooperation_case:{case_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"attachments": len(payload["attachments"])},
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        temp_path,
        media_type="application/zip",
        filename=f"cooperation_case_{case_id}.zip",
        background=BackgroundTask(os.unlink, temp_path),
    )

@router.delete("/api/cooperation-cases/{case_id}")
def delete_cooperation_case(
    case_id: int,
    payload: DeleteCooperationCaseRequest,
    http_request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if not payload.confirm:
        raise HTTPException(400, "请确认删除该合作记录")
    _visible_case(db, case_id)
    backup = db.backup(f"cooperation-case-{case_id}-delete")
    try:
        result = db.delete_cooperation_case(int(case_id))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    case_attachment_dir = _attachment_root() / str(int(case_id))
    if case_attachment_dir.exists():
        trash_dir = settings.output_dir / "trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        target = trash_dir / (
            f"cooperation-case-{int(case_id)}-"
            f"{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        )
        try:
            shutil.move(str(case_attachment_dir), str(target))
        except OSError:
            shutil.rmtree(case_attachment_dir, ignore_errors=True)
    root = settings.output_dir.resolve()
    for storage_key in result.pop("storage_keys", []):
        path = (settings.output_dir / str(storage_key)).resolve()
        if path.is_relative_to(root):
            path.unlink(missing_ok=True)
    db.audit(
        admin["id"],
        "cooperation.case_deleted",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "seq": result["seq"],
            "status": result["status"],
            "impact": result["impact"],
            "backup": str(backup),
        },
    )
    db.prune_backups(
        settings.backup_retention_days, settings.backup_retention_count, apply=True
    )
    return {**result, "deleted": True, "backup": str(backup)}

@router.patch("/api/creators/{platform}/{user_id}/cooperation")
def update_creator_cooperation(
    platform: str,
    user_id: str,
    request: CooperationUpdateRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    if not is_visible_platform(platform):
        raise HTTPException(404, "达人不存在")
    status = _validated_cooperation_status(request.status, allow_empty=True)
    expected = _validated_cooperation_status(
        request.expected_status, allow_empty=True
    )
    try:
        result = db.update_cooperation(
            platform,
            user_id,
            status,
            expected_status=expected,
            expected_updated_at=request.expected_updated_at,
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        message = str(exc)
        if "不存在" in message:
            raise HTTPException(404, message) from exc
        raise HTTPException(409, message) from exc
    if result.get("changed"):
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": result.get("previous_status") or "",
                "to": result.get("status") or "",
                "auto": False,
                "batch": False,
            },
        )
    if result.get("claimed"):
        db.audit(
            actor["id"],
            "creator.claimed",
            f"{platform}:{user_id}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"auto": True, "source": "cooperation"},
        )
    result["cooperation_status"] = result.get("status") or ""
    result["cooperation_status_label"] = _cooperation_label(
        result.get("status")
    )
    return result

@router.post("/api/creators/cooperation/batch")
def batch_update_cooperation(
    request: CooperationBatchRequest,
    http_request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    status = _validated_cooperation_status(request.status, allow_empty=True)
    for item in request.items:
        if not is_visible_platform(item.platform):
            raise HTTPException(400, "仅支持小红书和抖音")
        _validated_cooperation_status(item.expected_status, allow_empty=True)
    try:
        result = db.bulk_update_cooperation(
            [item.model_dump() for item in request.items],
            status,
            claim_user_id=int(actor["id"]),
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(400, str(exc)) from exc
    for change in result.get("changes", []):
        db.audit(
            actor["id"],
            "creator.cooperation_updated",
            f"{change['platform']}:{change['user_id']}",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={
                "from": change.get("previous_status") or "",
                "to": change.get("status") or "",
                "auto": False,
                "batch": True,
            },
        )
    claimed = sum(1 for change in result.get("changes", []) if change.get("claimed"))
    if claimed:
        db.audit(
            actor["id"],
            "creator.claimed_bulk",
            "cooperation",
            _client_ip(http_request),
            http_request.headers.get("user-agent", ""),
            details={"count": claimed, "auto": True, "source": "cooperation"},
        )
    return {
        "changed": result.get("changed", 0),
        "conflicts": result.get("conflicts", []),
        "claimed": claimed,
    }


@router.post("/api/cooperation-cases/{case_id}/attachments")
def upload_cooperation_attachment(
    case_id: int,
    http_request: Request,
    file: UploadFile = File(...),
    category: str = Form("other"),
    description: str = Form(""),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    actor = require_user(http_request)
    if category not in COOPERATION_ATTACHMENT_CATEGORIES:
        raise HTTPException(400, "无效的附件分类")
    if len(description) > 500:
        raise HTTPException(400, "附件说明过长")
    _visible_case(db, case_id)
    detail = db.cooperation_case_detail(int(case_id))
    if not detail:
        raise HTTPException(404, "合作记录不存在")
    original_name = re.sub(
        r"[\r\n\"]+", "_", Path(file.filename or "attachment").name
    )[:255]
    if not original_name:
        raise HTTPException(400, "附件文件名不能为空")
    content_type = (
        file.content_type
        or mimetypes.guess_type(original_name)[0]
        or "application/octet-stream"
    )
    if content_type not in settings.attachment_allowed_types:
        raise HTTPException(400, "不支持该附件类型")
    case_dir = _attachment_root() / str(int(case_id))
    case_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(original_name).suffix[:20]
    storage_name = f"{uuid.uuid4().hex}{suffix}"
    storage_key = f"cooperation_attachments/{int(case_id)}/{storage_name}"
    final_path = settings.output_dir / storage_key
    temp_path = case_dir / f".{uuid.uuid4().hex}.tmp"
    digest = hashlib.sha256()
    size = 0
    try:
        with temp_path.open("wb") as target:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > settings.attachment_max_bytes:
                    raise HTTPException(413, "附件超过大小限制")
                digest.update(chunk)
                target.write(chunk)
        with temp_path.open("rb") as handle:
            head = handle.read(64)
        if head.startswith((b"MZ", b"\x7fELF")):
            raise HTTPException(400, "附件内容疑似可执行文件")
        temp_path.replace(final_path)
        created = db.add_cooperation_attachment(
            case_id,
            original_name=original_name,
            storage_key=storage_key,
            content_type=content_type,
            size_bytes=size,
            sha256=digest.hexdigest(),
            category=category,
            description=description.strip(),
            uploaded_by=int(actor["id"]),
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise
    db.audit(
        actor["id"],
        "cooperation.attachment_uploaded",
        f"cooperation_case:{case_id}",
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={
            "attachment_id": created["id"],
            "name": original_name,
            "size": size,
            "category": category,
        },
    )
    payload = _cooperation_case_payload(db, case_id)
    payload["uploaded_attachment_id"] = created["id"]
    return payload
