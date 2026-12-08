from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    CreateRoundRequest,
    Database,
    Depends,
    HTTPException,
    JobBusyError,
    PlatformConfigError,
    PurgeRoundRequest,
    Query,
    Request,
    RunRoundRequest,
    _client_ip,
    _job_dict,
    _round_dict,
    _round_names_visible,
    _round_payload,
    get_db,
    is_visible_platform,
    load_registry,
    require_admin,
    require_collector,
    require_user,
    settings,
    start_round_job,
    terminate_job_process,
)

router = APIRouter()


def _visible_round_or_404(db: Database, round_id: int) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    return round_row


@router.get("/api/rounds")
def list_rounds(
    http_request: Request,
    include_archived: bool = False,
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    if include_archived:
        require_admin(http_request)
    jobs = db.latest_jobs_by_round()
    visible = _round_names_visible()
    items: list[dict[str, Any]] = []
    for row in db.list_rounds(include_archived=include_archived):
        payload = _round_dict(row)
        payload["job"] = _job_dict(jobs.get(int(row["id"]))) if visible else None
        items.append(payload)
    return items

@router.post("/api/rounds")
def create_round(
    request: CreateRoundRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    collector: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    words = []
    for word in request.keywords:
        word = str(word).strip()
        if word and word not in words:
            words.append(word)
    if not words:
        raise HTTPException(400, "至少需要一个关键词")
    platform_code = request.platform.strip().lower()
    provider_code = request.provider.strip().lower()
    if not is_visible_platform(platform_code):
        raise HTTPException(400, "仅支持小红书和抖音")
    try:
        registry = load_registry(settings)
        platform = registry.platform(platform_code)
        if provider_code not in {"auto", "cheapest", "default", *platform.providers.keys()}:
            raise PlatformConfigError(f"未知服务商: {provider_code}")
        if request.start:
            registry.resolve(platform_code, provider_code)
    except PlatformConfigError as exc:
        raise HTTPException(400, str(exc)) from exc

    try:
        round_id = db.create_round(
            words,
            pages=max(1, int(request.pages)),
            max_creators=int(request.max_creators) if request.max_creators else None,
            name=(request.name or "").strip() or None,
            category=(request.category or "").strip() or None,
            platform=platform_code,
            provider=provider_code,
            provider_fallback=request.provider_fallback,
            collection_mode=request.collection_mode,
        )
    except ValueError as exc:
        text = str(exc)
        message = (
            "轮次名称已存在"
            if "UNIQUE constraint failed: rounds.name" in text
            else text
        )
        raise HTTPException(400, message) from exc
    except Exception as exc:
        text = str(exc)
        message = (
            "轮次名称已存在"
            if "UNIQUE constraint failed: rounds.name" in text
            else "创建轮次失败，请检查参数"
        )
        raise HTTPException(400, message) from exc

    job_id = None
    if request.start:
        try:
            job_id, _ = start_round_job(
                db,
                settings,
                round_id,
                refresh_users=request.refresh_users,
                created_by=int(collector["id"]),
            )
        except JobBusyError as exc:
            db.delete_round(round_id)
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            db.delete_round(round_id)
            raise HTTPException(500, "任务启动失败，请稍后重试") from exc
    db.audit(
        collector["id"],
        "round.created",
        str(round_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"keywords": words, "platform": platform_code, "provider": provider_code},
    )
    return {"round": _round_payload(db, round_id), "job_id": job_id}

@router.get("/api/rounds/{round_id}")
def get_round(round_id: int, db: Database = Depends(get_db)) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    return _round_payload(db, round_id)

@router.get("/api/rounds/{round_id}/impact")
def round_impact(
    round_id: int,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    try:
        return db.round_impact(round_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc

@router.post("/api/rounds/{round_id}/archive")
def archive_round(
    round_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    try:
        db.archive_round(round_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "round.archived",
        str(round_id),
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return _round_payload(db, round_id)

@router.post("/api/rounds/{round_id}/restore")
def restore_round(
    round_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    try:
        db.restore_round(round_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    db.audit(
        admin["id"],
        "round.restored",
        str(round_id),
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return _round_payload(db, round_id)

@router.delete("/api/rounds/{round_id}")
def purge_round(
    round_id: int,
    payload: PurgeRoundRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    round_row = _visible_round_or_404(db, round_id)
    if (payload.confirm_name or "").strip() != str(round_row.get("name") or ""):
        raise HTTPException(400, "轮次名称确认不匹配")
    impact = db.round_impact(round_id)
    if not impact["can_purge"]:
        if impact["jobs_active"]:
            raise HTTPException(400, "该轮次仍有运行中的任务，请先取消")
        if impact.get("live_process"):
            raise HTTPException(400, "上一任务进程仍在退出，请稍后再试")
        raise HTTPException(400, "该轮次仍关联线索，不能永久删除；请使用归档")
    backup = db.backup(f"round-{round_id}-delete")
    try:
        result = db.delete_round(round_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.audit(
        admin["id"],
        "round.purged",
        str(round_id),
        _client_ip(request),
        request.headers.get("user-agent", ""),
        details={"impact": impact, "backup": str(backup)},
    )
    db.prune_backups(
        settings.backup_retention_days, settings.backup_retention_count, apply=True
    )
    return {**result, "backup": str(backup), "impact": impact}

@router.post("/api/rounds/{round_id}/run")
def run_round(
    round_id: int,
    request: RunRoundRequest,
    http_request: Request,
    db: Database = Depends(get_db),
    collector: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    round_row = _visible_round_or_404(db, round_id)
    if round_row.get("archived_at"):
        raise HTTPException(400, "已归档轮次不能运行采集，请先恢复")
    previous_provider = round_row.get("provider") or "auto"
    platform_code = str(round_row.get("platform") or "xhs")
    provider_code = (request.provider or round_row.get("provider") or "auto").strip().lower()
    try:
        registry = load_registry(settings)
        registry.resolve(platform_code, provider_code)
        if provider_code not in {"auto", "cheapest", "default"}:
            db.update_round(round_id, provider=provider_code)
        elif request.provider:
            db.update_round(round_id, provider=provider_code)
    except PlatformConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        job_id, log_path = start_round_job(
            db,
            settings,
            round_id,
            refresh_users=request.refresh_users,
            force=request.force,
            created_by=int(collector["id"]),
        )
    except JobBusyError as exc:
        db.update_round(round_id, provider=previous_provider)
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        db.update_round(round_id, provider=previous_provider)
        raise HTTPException(500, "任务启动失败，请稍后重试") from exc
    db.audit(
        collector["id"],
        "round.started",
        str(round_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"job_id": job_id, "provider": provider_code, "force": request.force},
    )
    return {"job_id": job_id, "log": str(log_path), "job": _job_dict(db.latest_job(round_id))}

@router.get("/api/rounds/{round_id}/facets")
def creator_facets(
    round_id: int,
    platform: str | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    result = db.creator_facets(round_id, platform=platform)
    if not _round_names_visible():
        result["sources"] = []
        result["labels"] = []
    return result

@router.get("/api/rounds/{round_id}/job")
def latest_job(round_id: int, db: Database = Depends(get_db)) -> dict[str, Any] | None:
    if not _round_names_visible():
        return None
    _visible_round_or_404(db, round_id)
    return _job_dict(db.latest_job(round_id))

@router.get("/api/rounds/{round_id}/jobs")
def round_jobs(
    round_id: int,
    db: Database = Depends(get_db),
    collector: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    return {"items": [_job_dict(item) for item in db.jobs_for_round(round_id)]}

@router.get("/api/jobs/active")
def active_job(db: Database = Depends(get_db)) -> dict[str, Any] | None:
    if not _round_names_visible():
        return None
    db.reconcile_stale_jobs(settings.job_stale_minutes)
    payload = _job_dict(db.latest_active_job())
    if payload is not None:
        payload["active_count"] = db.count_active_jobs()
    return payload

@router.get("/api/jobs/latest")
def latest_job_overall(db: Database = Depends(get_db)) -> dict[str, Any] | None:
    if not _round_names_visible():
        return None
    db.reconcile_stale_jobs(settings.job_stale_minutes)
    payload = _job_dict(db.latest_job_overall())
    if payload is not None:
        payload["active_count"] = db.count_active_jobs()
    return payload

@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(
    job_id: int,
    http_request: Request,
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_collector),
) -> dict[str, Any]:
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    _visible_round_or_404(db, int(job.get("round_id") or 0))
    if job.get("status") not in ("pending", "running"):
        raise HTTPException(409, "任务已结束")
    if actor.get("role") != "admin":
        starter = job.get("created_by")
        if starter is None or int(starter) != int(actor["id"]):
            raise HTTPException(403, "只能取消自己发起的任务")
    process_terminated = terminate_job_process(
        job.get("pid"), round_id=job.get("round_id"), job_id=job_id
    )
    if not process_terminated:
        process_terminated = terminate_job_process(
            job.get("pid"), round_id=job.get("round_id"), job_id=job_id
        )
    updated = db.cancel_job(job_id, cancelled_by=int(actor["id"]))
    db.audit(
        actor["id"],
        "job.cancelled",
        str(job_id),
        _client_ip(http_request),
        http_request.headers.get("user-agent", ""),
        details={"round_id": job.get("round_id")},
    )
    return {**(_job_dict(updated) or {}), "process_terminated": process_terminated}

@router.get("/api/rounds/{round_id}/calls")
def recent_calls(
    round_id: int,
    http_request: Request,
    collector: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    _visible_round_or_404(db, round_id)
    actor = require_user(http_request)
    job = db.latest_job(round_id)
    rows = db.recent_api_calls(
        round_id,
        limit=30,
        job_id=int(job["id"]) if job else None,
    )
    if actor.get("role") != "admin":
        for row in rows:
            row.pop("raw_file", None)
    return rows

@router.get("/api/rounds/{round_id}/log")
def job_log(
    round_id: int,
    http_request: Request,
    lines: int = Query(200, ge=1, le=2000),
    collector: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _visible_round_or_404(db, round_id)
    actor = require_user(http_request)
    show_path = actor.get("role") == "admin"
    job = db.latest_job(round_id)
    if not job:
        return {"path": "", "content": ""}
    path = settings.output_dir / "logs" / f"round_{round_id}_{job['id']}.log"
    if not path.exists():
        return {"path": str(path) if show_path else "", "content": ""}
    size = path.stat().st_size
    read_size = min(size, 512_000)
    with path.open("rb") as handle:
        handle.seek(size - read_size)
        text = handle.read().decode("utf-8", errors="replace")
    if read_size < size:
        text = text.split("\n", 1)[-1]
    content = text.splitlines()
    return {
        "path": str(path) if show_path else "",
        "content": "\n".join(content[-lines:]),
    }
