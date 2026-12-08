# ruff: noqa: F401
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .. import __version__ as APP_VERSION
from ..cooperation_statuses import (
    COOPERATION_OPEN_CODES,
    COOPERATION_STATUS_CODES,
    COOPERATION_TERMINAL_CODES,
    DEFAULT_COOPERATION_STATUS,
    NEW_COOPERATION_STATUS,
    normalize_cooperation_status,
)
from ..identity import (
    handle_from_raw_title,
    normalize_account_id,
    normalize_identity,
    split_platform_identity,
)
from ..lead_statuses import (
    DEFAULT_LEAD_SOURCE,
    DEFAULT_LEAD_STATUS,
    LEAD_STATUS_CODES,
    normalize_lead_source,
    normalize_lead_status,
)
from ..normalize import TIER_LABELS, derive_tags, normalize_tier_label, utc_now
from ..platform_scope import (
    VISIBLE_PLATFORM_CODES,
    VISIBLE_PLATFORM_SET,
    is_visible_platform,
    platform_scope,
)
from ..processes import pid_alive, process_matches
from ..statuses import DEFAULT_STATUS, normalize_status
from ..schema import SCHEMA



EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
EMAIL_SECURITY_MODES = {"ssl", "starttls", "none"}
EMAIL_ACCOUNT_SCOPES = {"personal", "shared"}


def _cooldown_until(value: Any, days: int) -> datetime | None:
    if not value or days <= 0:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(
        stamp.timestamp() + days * 86400, tz=timezone.utc
    )


def normalize_email_address(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text or not EMAIL_PATTERN.match(text):
        raise ValueError("邮箱格式不正确")
    return text


class JobBusyError(RuntimeError):
    """A round already has a pending or running job."""


SCHEMA_VERSION = 31

LEAD_IDENTITY_STATUSES = {"unverified", "verified", "mismatch", "not_found"}




TIER_LABELS_SQL = "(" + ", ".join(f"'{label}'" for label in TIER_LABELS) + ")"

TIER_SQL = f"""
CASE
    WHEN c.fans >= 1000000 THEN '顶流'
    WHEN c.fans >= 500000 THEN '头部'
    WHEN c.fans >= 100000 THEN '腰部'
    WHEN c.fans >= 10000 THEN '尾部'
    WHEN c.fans IS NOT NULL THEN '素人'
    WHEN cr.tier_label IN {TIER_LABELS_SQL} THEN cr.tier_label
    ELSE '未补全'
END
"""

DATA_ROUND_SQL = "COALESCE(NULLIF(cr.data_round, ''), r.name)"

CREATOR_FROM_SQL = """
FROM creator_rounds cr
JOIN rounds r ON r.id = cr.round_id
LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
LEFT JOIN notes n ON n.platform = cr.platform AND n.note_id = cr.top_note_id
LEFT JOIN users fu ON fu.id = c.follow_up_user_id
"""

ENRICHMENT_SQL = """
CASE
    WHEN c.fetched_at IS NULL OR c.fetched_at = '' THEN 'not_fetched'
    WHEN c.fans IS NOT NULL AND c.posted IS NOT NULL AND c.liked IS NOT NULL THEN 'complete'
    ELSE 'partial'
END
"""

ALL_ROUNDS_FROM_SQL = """
FROM (
    SELECT cr.*,
           COALESCE(sources.keyword_values, '[]') AS source_keywords_all,
           COALESCE(sources.label_values, '[]') AS source_labels_all
    FROM (
        SELECT cr.*,
               ROW_NUMBER() OVER (
                   PARTITION BY cr.platform, cr.user_id
                   ORDER BY cr.round_id DESC, cr.updated_at DESC
               ) AS rn
        FROM creator_rounds cr
        JOIN rounds active_round ON active_round.id = cr.round_id
        WHERE active_round.archived_at IS NULL
    ) cr
    LEFT JOIN (
        SELECT platform, user_id,
               MAX(CASE WHEN kind = 'keyword' THEN source_values END) AS keyword_values,
               MAX(CASE WHEN kind = 'label' THEN source_values END) AS label_values
        FROM (
            SELECT s.platform, s.user_id, s.kind, json_group_array(s.value) AS source_values
            FROM (
                SELECT DISTINCT s.platform, s.user_id, s.kind, s.value
                FROM creator_round_sources s
                JOIN rounds active2 ON active2.id = s.round_id
                WHERE active2.archived_at IS NULL
                ORDER BY s.platform, s.user_id, s.kind, s.value
            ) s
            GROUP BY s.platform, s.user_id, s.kind
        )
        GROUP BY platform, user_id
    ) sources ON sources.platform = cr.platform AND sources.user_id = cr.user_id
) cr
JOIN rounds r ON r.id = cr.round_id
LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
LEFT JOIN notes n ON n.platform = cr.platform AND n.note_id = cr.top_note_id
LEFT JOIN users fu ON fu.id = c.follow_up_user_id
"""

CREATOR_SELECT_SQL = f"""
SELECT cr.round_id, cr.platform, cr.user_id,
       c.nickname, c.avatar, c.fans, c.follows, c.posted, c.liked, c.collected, c.interaction,
       c.red_id, c.profile_url, c.verify_info, c.ip_location, c.tags_json AS creator_tags,
       cr.source_keywords, cr.source_labels,
       cr.sample_notes, cr.sample_likes, cr.sample_collected,
       cr.sample_comments, cr.sample_interactions, cr.top_note_id,
       cr.auto_tags, cr.status, cr.status AS round_status, cr.match_direction, cr.tags_manual, cr.remark,
       cr.data_round, cr.tier_label, cr.account_id,
       c.follow_up_user_id AS owner_user_id, c.followed_at AS claimed_at,
       COALESCE(fu.username, '') AS owner_username,
       c.cooperation_status, c.cooperation_updated_at,
       c.cooperation_count, c.cooperation_last_completed_at, c.cooperation_case_id,
       cr.updated_at, cr.cooperation_platform, cr.raw_title,
       n.title AS top_title, n.url AS top_url, n.liked AS top_liked,
       r.name AS round_name, {TIER_SQL} AS derived_tier,
       {ENRICHMENT_SQL} AS enrichment_status
"""

CREATOR_SELECT_ALL_SQL = CREATOR_SELECT_SQL.replace(
    "cr.source_keywords, cr.source_labels,",
    "COALESCE(cr.source_keywords_all, cr.source_keywords) AS source_keywords, "
    "COALESCE(cr.source_labels_all, cr.source_labels) AS source_labels,",
)

LEAD_FROM_SQL = """
FROM leads l
LEFT JOIN users u ON u.id = l.owner_user_id
LEFT JOIN rounds r ON r.id = l.source_round_id
LEFT JOIN rounds mr ON mr.id = l.matched_round_id
"""

ROUND_FIELDS = {
    "name",
    "status",
    "pages",
    "max_creators",
    "platform",
    "provider",
    "started_at",
    "finished_at",
    "cost_tokens",
    "error",
    "latest_run_id",
}
JOB_FIELDS = {
    "status",
    "stage",
    "progress_done",
    "progress_total",
    "cost",
    "error",
    "pid",
    "created_by",
    "cancelled_by",
    "cancelled_at",
    "started_at",
    "finished_at",
    "heartbeat_at",
}
REVIEW_FIELDS = {"status", "match_direction", "tags_manual", "remark"}

_SCHEMA_LOCK = threading.RLock()
_SCHEMA_READY: dict[str, tuple[bool, bool]] = {}
