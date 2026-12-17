# ruff: noqa: F401,F403
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from starlette.requests import Request

from ..cooperation_statuses import (
    COOPERATION_OPEN_CODES,
    COOPERATION_STATUS_CODES,
    COOPERATION_STATUS_LABELS,
    normalize_cooperation_status,
)
from ..db import Database
from ..lead_statuses import (
    LEAD_IDENTITY_LABELS,
    LEAD_SOURCE_LABELS,
    LEAD_STATUS_CODES,
    LEAD_STATUS_LABELS,
    normalize_lead_status,
)
from ..normalize import format_fans_wan, normalize_tier_label, split_tags
from ..panel.queries import JOB_STATUS_LABELS, PLATFORM_LABELS, ROUND_STATUS_LABELS
from ..platform_scope import is_visible_platform
from ..statuses import STATUS_CODES, STATUS_LABELS, normalize_status
from .dependencies import require_user
from .state import _round_names_visible, settings


def _json_list(value: Any) -> list[Any]:
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return []
    return loaded if isinstance(loaded, list) else []

PROVIDER_LABELS = {
    "auto": "自动",
    "cheapest": "自动（最便宜）",
    "default": "自动",
    "dataflow": "DataFlow",
    "rnote": "Rnote",
    "everyinfra": "EveryInfra",
    "tikhub": "TikHub",
    "justoneapi": "JustOneAPI",
    "socialdatax": "SocialDataX",
    "redfox": "RedFoxHub",
}

def _round_dict(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    platform = str(row.get("platform") or "xhs")
    provider = str(row.get("provider") or "dataflow")
    payload["status_label"] = ROUND_STATUS_LABELS.get(str(row.get("status")), str(row.get("status")))
    payload["platform"] = platform
    payload["platform_label"] = PLATFORM_LABELS.get(platform, platform)
    payload["provider"] = provider
    payload["provider_label"] = PROVIDER_LABELS.get(provider, provider)
    payload["archived"] = bool(row.get("archived_at"))
    if payload["archived"]:
        payload["status_label"] = "已归档"
    if not _round_names_visible():
        return {
            key: payload.get(key)
            for key in (
                "id",
                "name",
                "status",
                "status_label",
                "created_at",
                "started_at",
                "finished_at",
                "archived_at",
                "archived",
                "collection_mode",
                "provider_fallback",
            )
        } | {"name": ""}
    return payload

def _job_dict(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    payload = dict(job)
    payload.pop("pid", None)
    payload["status_label"] = JOB_STATUS_LABELS.get(str(job.get("status")), str(job.get("status")))
    return payload

def _round_payload(db: Database, round_id: int) -> dict[str, Any]:
    row = db.get_round(round_id)
    if not row:
        raise HTTPException(404, "轮次不存在")
    keywords = db.get_round_keywords(round_id, include_disabled=True)
    payload = _round_dict(row)
    payload["keywords"] = "、".join(item["word"] for item in keywords)
    payload["keyword_details"] = keywords
    payload["summary"] = db.round_summary(round_id)
    payload["job"] = _job_dict(db.latest_job(round_id))
    if not _round_names_visible():
        payload["keywords"] = ""
        payload["keyword_details"] = []
        payload["summary"] = {}
        payload["job"] = None
    return payload

def _cooperation_label(value: Any) -> str:
    code = normalize_cooperation_status(value, default="")
    if not code:
        return "未进入"
    return COOPERATION_STATUS_LABELS.get(code, code)

COOPERATION_ATTACHMENT_CATEGORIES = {
    "contract": "合同/协议",
    "quote": "报价/沟通",
    "screenshot": "截图",
    "settlement": "结算凭证",
    "other": "其他",
}

def _case_dict(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    status = normalize_cooperation_status(payload.get("status"), default="")
    payload["status"] = status
    payload["status_label"] = COOPERATION_STATUS_LABELS.get(status, status)
    payload["active"] = status in COOPERATION_OPEN_CODES
    return payload

def _case_event_dict(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    payload["from_status_label"] = _cooperation_label(
        payload.get("status_from") or ""
    )
    payload["to_status_label"] = _cooperation_label(payload.get("status_to") or "")
    return payload

def _attachment_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "case_id": int(row["case_id"]),
        "event_id": row.get("event_id"),
        "original_name": row.get("original_name") or "",
        "content_type": row.get("content_type") or "",
        "size_bytes": int(row.get("size_bytes") or 0),
        "sha256": row.get("sha256") or "",
        "category": row.get("category") or "other",
        "category_label": COOPERATION_ATTACHMENT_CATEGORIES.get(
            row.get("category") or "other", "其他"
        ),
        "description": row.get("description") or "",
        "uploaded_by": row.get("uploaded_by"),
        "uploaded_by_username": row.get("uploaded_by_username") or "",
        "created_at": row.get("created_at") or "",
        "download_url": f"/api/cooperation-attachments/{int(row['id'])}",
    }

def _work_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "case_id": int(row["case_id"]),
        "platform": row.get("platform") or "",
        "url": row.get("url") or "",
        "title": row.get("title") or "",
        "published_at": row.get("published_at") or "",
        "note": row.get("note") or "",
        "created_by": row.get("created_by"),
        "created_by_username": row.get("created_by_username") or "",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
    }

def _cooperation_case_payload(db: Database, case_id: int) -> dict[str, Any]:
    detail = db.cooperation_case_detail(int(case_id))
    if not detail:
        raise HTTPException(404, "合作记录不存在")
    case = _case_dict(detail["case"])
    if not is_visible_platform(case.get("platform")):
        raise HTTPException(404, "合作记录不存在")
    case["summary_info"] = detail["summary"]
    creator_platform = case["platform"]
    creator_user_id = case["user_id"]
    creator = db.get_creator(creator_platform, creator_user_id) or {}
    case["creator"] = {
        "platform": creator_platform,
        "user_id": creator_user_id,
        "nickname": creator.get("nickname") or "",
        "avatar": creator.get("avatar") or "",
        "follow_up_user_id": creator.get("follow_up_user_id"),
    }
    return {
        "case": case,
        "summary": detail["summary"],
        "events": [_case_event_dict(item) for item in detail["events"]],
        "attachments": [
            _attachment_dict(item) for item in detail["attachments"]
        ],
        "works": [_work_dict(item) for item in detail["works"]],
    }

def _validate_work_payload(work: Any) -> dict[str, Any]:
    if not isinstance(work, dict):
        raise HTTPException(400, "作品数据格式错误")
    url = str(work.get("url") or "").strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(400, "作品链接必须是 http/https 地址")
    if len(url) > 2000:
        raise HTTPException(400, "作品链接过长")
    title = str(work.get("title") or "").strip()
    note = str(work.get("note") or "").strip()
    if len(title) > 500 or len(note) > 2000:
        raise HTTPException(400, "作品标题或备注过长")
    return {
        "platform": str(work.get("platform") or "").strip()[:40],
        "url": url,
        "title": title,
        "published_at": str(work.get("published_at") or "").strip()[:40] or None,
        "note": note,
    }

def _attachment_root() -> Path:
    return settings.output_dir / "cooperation_attachments"

def _case_actor(request: Request) -> dict[str, Any]:
    return require_user(request)

def _case_error(exc: ValueError, *, conflict: bool = True) -> HTTPException:
    message = str(exc)
    return HTTPException(409 if conflict else 400, message)

def _creator_dict(row: dict[str, Any]) -> dict[str, Any]:
    auto_tags = [str(tag) for tag in _json_list(row.get("auto_tags"))]
    manual_tags = split_tags(row.get("tags_manual"))
    tags = list(dict.fromkeys([*auto_tags, *manual_tags]))
    source_keywords = [str(item) for item in _json_list(row.get("source_keywords"))]
    source_labels = [str(item) for item in _json_list(row.get("source_labels"))]
    fans = row.get("fans")
    user_id = row["user_id"]
    account_id = row.get("account_id")
    if account_id is None:
        account_id = "" if str(user_id).startswith("import:") else user_id
    tier_label = normalize_tier_label(fans, row.get("tier_label")) or "—"
    data_round = row.get("data_round") or row.get("round_name") or ""
    row_status = normalize_status(row.get("status"))
    cooperation_status = normalize_cooperation_status(
        row.get("cooperation_status"), default=""
    )
    payload = {
        "key": f"{row['platform']}|{row['user_id']}",
        "round_id": row.get("round_id"),
        "platform": row["platform"],
        "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
        "user_id": row["user_id"],
        "account_id": account_id,
        "nickname": row.get("nickname") or "(未补全)",
        "avatar": row.get("avatar") or "",
        "fans": fans,
        "follows": row.get("follows"),
        "collected": row.get("collected"),
        "fans_wan": format_fans_wan(fans) if fans is not None else "—",
        "fans_tier": tier_label,
        "round_name": row.get("round_name") or "",
        "data_round": data_round,
        "status": row_status,
        "status_label": STATUS_LABELS.get(row_status, row_status),
        "round_status": normalize_status(row.get("round_status") or row.get("status")),
        "round_status_label": STATUS_LABELS.get(
            normalize_status(row.get("round_status") or row.get("status")),
            normalize_status(row.get("round_status") or row.get("status")),
        ),
        "cooperation_status": cooperation_status,
        "cooperation_status_label": (
            _cooperation_label(cooperation_status) if cooperation_status else ""
        ),
        "cooperation_updated_at": row.get("cooperation_updated_at") or "",
        "cooperation_count": int(row.get("cooperation_count") or 0),
        "cooperation_last_completed_at": row.get("cooperation_last_completed_at") or "",
        "cooperation_case_id": row.get("cooperation_case_id"),
        "updated_at": row.get("updated_at") or "",
        "enrichment_status": row.get("enrichment_status") or "not_fetched",
        "match_direction": row.get("match_direction") or "",
        "posted": row.get("posted"),
        "liked": row.get("liked"),
        "interaction": row.get("interaction"),
        "tags": "、".join(tags),
        "auto_tags": auto_tags,
        "tags_manual": row.get("tags_manual") or "",
        "profile_url": row.get("profile_url") or "",
        "red_id": row.get("red_id") or "",
        "top_title": row.get("top_title") or "",
        "top_url": row.get("top_url") or "",
        "top_liked": row.get("top_liked"),
        "source_keywords": source_keywords,
        "source_labels": source_labels,
        "matched_keywords": "、".join(source_keywords),
        "source": "、".join(source_labels),
        "remark": row.get("remark") or "",
        "owner_user_id": (
            row.get("follow_up_user_id")
            if row.get("follow_up_user_id") is not None
            else row.get("owner_user_id")
        ),
        "owner_username": row.get("owner_username") or "",
        "claimed_at": row.get("followed_at") or row.get("claimed_at"),
        "cooperation_platform": row.get("cooperation_platform") or "",
        "raw_title": row.get("raw_title") or "",
        "sample_notes": row.get("sample_notes") or 0,
        "sample_likes": row.get("sample_likes") or 0,
        "sample_collected": row.get("sample_collected") or 0,
        "sample_comments": row.get("sample_comments") or 0,
        "sample_interactions": row.get("sample_interactions") or 0,
        "ip_location": row.get("ip_location") or "",
        "verify_info": row.get("verify_info") or "",
        "fetched_at": row.get("fetched_at") or "",
    }
    if not _round_names_visible():
        payload["round_name"] = ""
        payload["data_round"] = ""
        payload["source_keywords"] = []
        payload["source_labels"] = []
        payload["matched_keywords"] = ""
        payload["source"] = ""
    return payload

def _queue_item(row: dict[str, Any]) -> dict[str, Any]:
    status = normalize_status(row.get("status"))
    payload = {
        "key": f"{row['platform']}|{row['user_id']}",
        "round_id": int(row["round_id"]),
        "round_name": row.get("round_name") or "",
        "platform": row["platform"],
        "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
        "user_id": row["user_id"],
        "nickname": row.get("nickname") or "(未补全)",
        "avatar": row.get("avatar") or "",
        "fans": row.get("fans"),
        "fans_wan": format_fans_wan(row.get("fans")) if row.get("fans") is not None else "—",
        "interaction": row.get("interaction"),
        "tier": row.get("derived_tier") or "—",
        "sample_notes": int(row.get("sample_notes") or 0),
        "sample_interactions": int(row.get("sample_interactions") or 0),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "owner_user_id": row.get("owner_user_id"),
        "owner_username": row.get("owner_username") or "",
        "match_direction": row.get("match_direction") or "",
        "source_keywords": [str(item) for item in _json_list(row.get("source_keywords"))],
        "updated_at": row.get("updated_at") or "",
    }
    if not _round_names_visible():
        payload["round_name"] = ""
        payload["source_keywords"] = []
    return payload


def _lead_dict(row: dict[str, Any]) -> dict[str, Any]:
    status = normalize_lead_status(row.get("status"))
    payload = {
        "id": int(row["id"]),
        "platform": row.get("platform") or "xhs",
        "platform_label": PLATFORM_LABELS.get(row.get("platform") or "xhs", row.get("platform") or "xhs"),
        "nickname": row.get("nickname") or "",
        "account_id": row.get("account_id") or "",
        "platform_handle": row.get("platform_handle") or "",
        "identity_status": row.get("identity_status") or "unverified",
        "identity_status_label": LEAD_IDENTITY_LABELS.get(
            row.get("identity_status") or "unverified",
            row.get("identity_status") or "unverified",
        ),
        "identity_confidence": row.get("identity_confidence") or "",
        "identity_provider": row.get("identity_provider") or "",
        "identity_checked_at": row.get("identity_checked_at"),
        "identity_note": row.get("identity_note") or "",
        "profile_url": row.get("profile_url") or "",
        "raw_title": row.get("raw_title") or "",
        "source": row.get("source") or "",
        "source_label": LEAD_SOURCE_LABELS.get(row.get("source") or "", row.get("source") or ""),
        "source_round_id": row.get("source_round_id"),
        "source_round_name": row.get("source_round_name") or "",
        "owner_user_id": row.get("owner_user_id"),
        "owner_username": row.get("owner_username") or "",
        "status": status,
        "status_label": LEAD_STATUS_LABELS.get(status, status),
        "legacy_user_id": row.get("legacy_user_id") or "",
        "created_by": row.get("created_by"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "converted_platform": row.get("converted_platform") or "",
        "converted_user_id": row.get("converted_user_id") or "",
        "converted_at": row.get("converted_at"),
        "matched_platform": row.get("matched_platform") or "",
        "matched_user_id": row.get("matched_user_id") or "",
        "matched_round_id": row.get("matched_round_id"),
        "matched_round_name": row.get("matched_round_name") or "",
        "matched_at": row.get("matched_at"),
        "match_confidence": row.get("match_confidence") or "",
    }
    if not _round_names_visible():
        payload["source_round_name"] = ""
        payload["matched_round_name"] = ""
        if payload["match_confidence"] == "round_account_id":
            payload["match_confidence"] = "auto"
        if payload["identity_confidence"] == "round_account_id":
            payload["identity_confidence"] = "auto"
    return payload

def _lead_detail(db: Database, lead_id: int) -> dict[str, Any]:
    lead = db.get_lead(lead_id)
    if not lead:
        raise HTTPException(404, "线索不存在")
    payload = _lead_dict(lead)
    payload["raw_json"] = _safe_json_object(lead.get("raw_json"))
    rounds = db.lead_rounds(lead_id)
    attempts = db.lead_attempts(lead_id)
    identity_events = db.lead_identity_events(lead_id)
    if not _round_names_visible():
        for item in rounds:
            item["round_name"] = ""
            if "data_round" in item:
                item["data_round"] = ""
            if "source_keywords" in item:
                item["source_keywords"] = []
        for item in (*attempts, *identity_events):
            if item.get("confidence") == "round_account_id":
                item["confidence"] = "auto"
    payload["rounds"] = rounds
    payload["attempts"] = attempts
    payload["identity_events"] = identity_events
    matched_platform = str(lead.get("matched_platform") or "")
    matched_user_id = str(lead.get("matched_user_id") or "")
    if matched_platform and matched_user_id:
        creator = db.get_creator(matched_platform, matched_user_id)
        payload["matched_creator"] = (
            {
                "platform": matched_platform,
                "user_id": matched_user_id,
                "nickname": (creator or {}).get("nickname") or "",
                "avatar": (creator or {}).get("avatar") or "",
                "fans": (creator or {}).get("fans"),
                "profile_url": (creator or {}).get("profile_url") or "",
            }
            if creator
            else None
        )
    else:
        payload["matched_creator"] = None
    return payload

def _checked_raw_json(value: Any) -> Any:
    if value is None:
        return {}
    text = json.dumps(value, ensure_ascii=False)
    if len(text.encode("utf-8")) > 100_000:
        raise HTTPException(400, "原始数据字段过大")
    return value

def _lead_identifiable(
    nickname: Any, account_id: Any, platform_handle: Any, profile_url: Any
) -> bool:
    return any(
        str(value or "").strip()
        for value in (nickname, account_id, platform_handle, profile_url)
    )

def _validate_owner(db: Database, owner_user_id: int | None) -> None:
    if owner_user_id is None:
        return
    user = db.get_user(int(owner_user_id))
    if not user or user.get("disabled"):
        raise HTTPException(400, "负责人不存在或已禁用")
    if user.get("role") != "admin" and not user.get("can_edit_leads"):
        raise HTTPException(400, "负责人必须拥有线索权限")

def _ensure_lead_owner(
    lead: dict[str, Any], actor: dict[str, Any], action: str = "处理"
) -> None:
    if actor.get("role") == "admin":
        return
    owner = lead.get("owner_user_id")
    if owner is not None and int(owner) != int(actor["id"]):
        raise HTTPException(403, f"只能{action}自己负责的线索")

def _check_owner_change(actor: dict[str, Any], owner_user_id: int | None) -> None:
    if actor.get("role") != "admin" and owner_user_id not in (None, actor["id"]):
        raise HTTPException(403, "只能将线索分配给自己")

def _validate_lead_status(value: str | None) -> str | None:
    if value is None:
        return None
    code = normalize_lead_status(value, default="")
    if code not in LEAD_STATUS_CODES:
        raise HTTPException(400, "无效的线索状态")
    return code

def _detail_payload(db: Database, round_id: int, platform: str, user_id: str) -> dict[str, Any]:
    round_row = db.get_round(round_id)
    if not round_row or not is_visible_platform(round_row.get("platform")):
        raise HTTPException(404, "轮次不存在")
    rows = db.creator_table(round_id, platform=platform, user_id=user_id)
    row = rows[0] if rows else None
    if not row:
        raise HTTPException(404, "达人不存在")
    detail = db.creator_detail(round_id, platform, user_id)
    if not detail:
        raise HTTPException(404, "达人详情不存在")
    payload = _creator_dict(row)
    payload.update(
        {
            "desc": detail.get("desc") or "",
            "creator_tags": _json_list(detail.get("tags_json")),
            "raw_json": _safe_json_object(detail.get("raw_json")),
            "cooperation_cases": [
                {
                    **item,
                    "status_label": _cooperation_label(item.get("status")),
                }
                for item in db.cooperation_cases(platform, user_id)
            ],
            "cooperation_summary": db.cooperation_summary(platform, user_id),
            "cooperation_history": db.cooperation_history(platform, user_id, 20),
            "notes": [
                {
                    "note_id": note.get("note_id"),
                    "title": note.get("title") or "",
                    "type": note.get("type") or "",
                    "published_at": note.get("published_at"),
                    "liked": note.get("liked") or 0,
                    "collected": note.get("collected") or 0,
                    "comments": note.get("comments") or 0,
                    "shares": note.get("shares") or 0,
                    "url": note.get("url") or "",
                    "keywords": (
                        note.get("keywords") or []
                        if _round_names_visible()
                        else []
                    ),
                }
                for note in detail.get("notes") or []
            ],
        }
    )
    return payload

def _safe_json_object(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}

def _validated_status(value: str | None) -> str | None:
    if value is None:
        return None
    code = normalize_status(value, default="")
    if code not in STATUS_CODES:
        raise HTTPException(400, "无效的采用状态")
    return code

def _validated_cooperation_status(
    value: str | None, *, allow_empty: bool = False
) -> str | None:
    if value is None:
        return None
    if not str(value).strip():
        if allow_empty:
            return ""
        raise HTTPException(400, "无效的合作状态")
    code = normalize_cooperation_status(value, default="")
    if code not in COOPERATION_STATUS_CODES:
        raise HTTPException(400, "无效的合作状态")
    return code
__all__ = [name for name in globals() if not name.startswith("__")]
