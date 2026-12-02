# ruff: noqa: F401,F403
from __future__ import annotations

import csv
import io
import os
import tempfile
from pathlib import Path
from typing import Any, Generator, Iterable

from fastapi.responses import FileResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from starlette.background import BackgroundTask

from ..db import Database
from ..panel.queries import EXPORT_COLUMNS


def _csv(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]

EXPORT_FIELDS = {
    "昵称": "nickname",
    "粉丝数": "fans",
    "粉丝数(万)": "fans_wan",
    "粉丝层级": "fans_tier",
    "数据轮次": "data_round",
    "采用状态": "status_label",
    "合作状态": "cooperation_status_label",
    "合作更新时间": "cooperation_updated_at",
    "匹配方向": "match_direction",
    "备注": "remark",
    "笔记数": "posted",
    "总点赞": "liked",
    "互动量": "interaction",
    "标签": "tags",
    "主页URL": "profile_url",
    "账号ID": "account_id",
    "代表作": "top_title",
    "命中关键词": "matched_keywords",
    "来源标签": "source",
    "平台": "platform_label",
    "负责人": "owner_username",
    "合作主平台": "cooperation_platform",
    "合作次数": "cooperation_count",
    "最近完成合作": "cooperation_last_completed_at",
    "原始标题": "raw_title",
    "样本笔记": "sample_notes",
    "样本点赞": "sample_likes",
    "样本互动": "sample_interactions",
}

def _safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value

def _export_value(item: dict[str, Any], header: str) -> Any:
    key = EXPORT_FIELDS[header]
    value = item.get(key)
    if key in ("fans", "posted", "liked", "interaction") and value is None:
        value = ""
    return _safe_cell(value)

def _creator_export_columns(actor: dict[str, Any]) -> list[str]:
    return list(EXPORT_COLUMNS)

def _lead_export_columns(actor: dict[str, Any]) -> list[str]:
    return list(LEAD_EXPORT_COLUMNS)

def _iter_export_items(
    db: Database,
    round_id: int | None,
    filters: dict[str, Any],
    page_size: int = 500,
    sort: str = "fans",
    order: str = "desc",
) -> Generator[dict[str, Any], None, None]:
    from .common import _creator_dict

    for raw in db.iter_creator_export(
        round_id,
        sort=sort,
        order=order,
        page_size=page_size,
        **filters,
    ):
        yield _creator_dict(raw)

LEAD_EXPORT_COLUMNS = [
    "昵称",
    "平台",
    "账号 ID",
    "平台用户 ID",
    "身份状态",
    "主页 URL",
    "原始标题",
    "来源",
    "来源轮次",
    "负责人",
    "线索状态",
    "创建时间",
    "更新时间",
    "关联达人 ID",
    "匹配轮次",
    "匹配时间",
    "转换达人 ID",
]

def _iter_lead_export_rows(
    db: Database,
    round_id: int | None,
    platform: str | None,
    search: str | None,
    statuses: list[str],
    source: str | None,
    owner: str | None,
    sort: str = "updated_at",
    order: str = "desc",
    page_size: int = 200,
) -> Generator[dict[str, Any], None, None]:
    from .common import _lead_dict

    for item in db.iter_lead_export(
        round_id=round_id,
        platform=platform,
        search=search,
        statuses=statuses,
        sources=_csv(source),
        owner=owner,
        sort=sort,
        order=order,
        page_size=page_size,
    ):
        yield _lead_dict(item)

def _lead_export_value(row: dict[str, Any], column: str) -> Any:
    mapping = {
        "昵称": "nickname",
        "平台": "platform_label",
        "账号 ID": "platform_handle",
        "平台用户 ID": "account_id",
        "身份状态": "identity_status_label",
        "主页 URL": "profile_url",
        "原始标题": "raw_title",
        "来源": "source_label",
        "来源轮次": "source_round_name",
        "负责人": "owner_username",
        "线索状态": "status_label",
        "创建时间": "created_at",
        "更新时间": "updated_at",
        "关联达人 ID": "matched_user_id",
        "匹配轮次": "matched_round_name",
        "匹配时间": "matched_at",
        "转换达人 ID": "converted_user_id",
    }
    value = row.get(mapping.get(column, column))
    if column == "负责人" and not value:
        return "未分配"
    return _safe_cell(value if value is not None else "")

def _xlsx_response(
    items: Iterable[dict[str, Any]],
    filename: str,
    columns: list[str] | None = None,
) -> FileResponse:
    headers = columns or list(EXPORT_COLUMNS)
    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    temp_path = Path(temp.name)
    temp.close()
    iterator = iter(items)
    try:
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("达人数据")
        sheet.freeze_panes = "A2"
        for index, header in enumerate(headers, 1):
            sheet.column_dimensions[get_column_letter(index)].width = min(
                max(10, len(header) * 2 + 4), 40
            )
        sheet.append(headers)
        for item in iterator:
            sheet.append([_export_value(item, header) for header in headers])
        workbook.save(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    finally:
        close = getattr(iterator, "close", None)
        if close is not None:
            close()
    return FileResponse(
        temp_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
        background=BackgroundTask(os.unlink, temp_path),
    )
__all__ = [name for name in globals() if not name.startswith("__")]
