from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    BackgroundTask,
    Database,
    Depends,
    FileResponse,
    Generator,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    StreamingResponse,
    Workbook,
    _all_creator_filters,
    _creator_export_columns,
    _csv,
    _export_value,
    _iter_export_items,
    _iter_lead_export_rows,
    _lead_export_columns,
    _lead_export_value,
    _validated_lead_statuses,
    _validated_owner_filter,
    _xlsx_response,
    csv,
    get_db,
    io,
    is_visible_platform,
    os,
    re,
    require_collector,
    require_user,
    settings,
    tempfile,
)

router = APIRouter()


@router.get("/api/leads/export")
def export_leads(
    export_format: str = Query("csv", alias="format", pattern="^(csv|xlsx)$"),
    round_id: int | None = None,
    platform: str | None = None,
    search: str | None = None,
    status: str | None = None,
    source: str | None = None,
    owner: str | None = None,
    sort: str = "updated_at",
    order: str = "desc",
    db: Database = Depends(get_db),
    actor: dict[str, Any] = Depends(require_user),
) -> Response:
    if round_id is not None:
        round_row = db.get_round(round_id)
        if not round_row or not is_visible_platform(round_row.get("platform")):
            raise HTTPException(404, "轮次不存在")
    if platform and not is_visible_platform(platform):
        raise HTTPException(400, "线索库仅支持小红书和抖音")
    statuses = _validated_lead_statuses(status)
    owner_filter = _validated_owner_filter(owner)
    columns = _lead_export_columns(actor)
    if export_format == "csv":
        filename = "codata_leads.csv"

        def generate() -> Generator[bytes, None, None]:
            yield "\ufeff".encode("utf-8")
            buffer = io.StringIO()
            writer = csv.writer(buffer, lineterminator="\r\n")
            writer.writerow(columns)
            yield buffer.getvalue().encode("utf-8")
            with Database(settings.output_dir) as stream_db:
                for row in _iter_lead_export_rows(
                    stream_db, round_id, platform, search, statuses, source, owner_filter, sort, order
                ):
                    buffer.seek(0)
                    buffer.truncate(0)
                    writer.writerow(
                        [_lead_export_value(row, column) for column in columns]
                    )
                    yield buffer.getvalue().encode("utf-8")

        return StreamingResponse(
            generate(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    temp_path = Path(temp.name)
    temp.close()
    try:
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("线索")
        sheet.freeze_panes = "A2"
        sheet.append(columns)
        for row in _iter_lead_export_rows(
            db, round_id, platform, search, statuses, source, owner_filter, sort, order
        ):
            sheet.append([_lead_export_value(row, column) for column in columns])
        workbook.save(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        temp_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="codata_leads.xlsx",
        background=BackgroundTask(os.unlink, temp_path),
    )

@router.get("/api/rounds/{round_id}/export")
def export_round(
    round_id: int,
    http_request: Request,
    export_format: str = Query("xlsx", alias="format", pattern="^(csv|xlsx)$"),
    scope: str = Query("filtered", pattern="^(filtered|all)$"),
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
    collector: dict[str, Any] = Depends(require_collector),
    db: Database = Depends(get_db),
) -> Response:
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    if scope == "all":
        platform = None
        search = None
        status = None
        tier = None
        direction = None
        source = None
        source_mode = "any"
        label = None
        owner = None
        cooperation = None
        cooperation_stale_days = None
        min_fans = None
        max_fans = None
        only_unenriched = False
        needs_action = False
    actor = require_user(http_request)
    columns = _creator_export_columns(actor)
    filters = {
        "platform": platform,
        "search": search,
        **_all_creator_filters(
            status, tier, direction, source, cooperation, cooperation_stale_days
        ),
        "source_mode": source_mode,
        "labels": _csv(label),
        "owner": _validated_owner_filter(owner),
        "min_fans": min_fans,
        "max_fans": max_fans,
        "only_unenriched": only_unenriched,
        "needs_action": needs_action,
        "action_actor_id": int(actor["id"]),
    }
    suffix = re.sub(r"[^A-Za-z0-9_-]+", "_", platform or "all")[:40]
    if export_format == "csv":
        filename = f"codata_round_{round_id}_{suffix}_{scope}.csv"

        def generate_csv() -> Generator[bytes, None, None]:
            yield "\ufeff".encode("utf-8")
            header_buffer = io.StringIO()
            header_writer = csv.writer(header_buffer, lineterminator="\r\n")
            header_writer.writerow(columns)
            yield header_buffer.getvalue().encode("utf-8")
            row_buffer = io.StringIO()
            row_writer = csv.writer(row_buffer, lineterminator="\r\n")
            with Database(settings.output_dir) as stream_db:
                for item in _iter_export_items(stream_db, round_id, filters, sort=sort, order=order):
                    row_buffer.seek(0)
                    row_buffer.truncate(0)
                    row_writer.writerow(
                        [_export_value(item, header) for header in columns]
                    )
                    yield row_buffer.getvalue().encode("utf-8")

        return StreamingResponse(
            generate_csv(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    filename = f"codata_round_{round_id}_{suffix}_{scope}.xlsx"
    return _xlsx_response(
        _iter_export_items(db, round_id, filters, sort=sort, order=order),
        filename,
        columns,
    )

@router.get("/api/creators/export")
def export_all_creators(
    http_request: Request,
    export_format: str = Query("xlsx", alias="format", pattern="^(csv|xlsx)$"),
    scope: str = Query("filtered", pattern="^(filtered|all)$"),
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
    db: Database = Depends(get_db),
) -> Response:
    if platform and not is_visible_platform(platform):
        raise HTTPException(400, "达人库仅支持小红书和抖音")
    if scope == "all":
        platform = None
        search = None
        status = None
        tier = None
        direction = None
        source = None
        source_mode = "any"
        label = None
        owner = None
        cooperation = None
        cooperation_stale_days = None
        min_fans = None
        max_fans = None
        only_unenriched = False
        needs_action = False
    actor = require_user(http_request)
    columns = _creator_export_columns(actor)
    filters = {
        "platform": platform,
        "search": search,
        **_all_creator_filters(
            status, tier, direction, source, cooperation, cooperation_stale_days
        ),
        "source_mode": source_mode,
        "labels": _csv(label),
        "owner": _validated_owner_filter(owner),
        "min_fans": min_fans,
        "max_fans": max_fans,
        "only_unenriched": only_unenriched,
        "needs_action": needs_action,
        "action_actor_id": int(actor["id"]),
    }
    suffix = re.sub(r"[^A-Za-z0-9_-]+", "_", platform or "all")[:40]
    if export_format == "csv":
        filename = f"codata_all_{suffix}_{scope}.csv"

        def generate_csv() -> Generator[bytes, None, None]:
            yield "\ufeff".encode("utf-8")
            header_buffer = io.StringIO()
            header_writer = csv.writer(header_buffer, lineterminator="\r\n")
            header_writer.writerow(columns)
            yield header_buffer.getvalue().encode("utf-8")
            row_buffer = io.StringIO()
            row_writer = csv.writer(row_buffer, lineterminator="\r\n")
            with Database(settings.output_dir) as stream_db:
                for item in _iter_export_items(stream_db, None, filters, sort=sort, order=order):
                    row_buffer.seek(0)
                    row_buffer.truncate(0)
                    row_writer.writerow(
                        [_export_value(item, header) for header in columns]
                    )
                    yield row_buffer.getvalue().encode("utf-8")

        return StreamingResponse(
            generate_csv(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    filename = f"codata_all_{suffix}_{scope}.xlsx"
    return _xlsx_response(
        _iter_export_items(db, None, filters, sort=sort, order=order),
        filename,
        columns,
    )
