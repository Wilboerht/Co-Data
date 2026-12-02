from __future__ import annotations

import re

VISIBLE_PLATFORM_CODES = ("xhs", "douyin")
VISIBLE_PLATFORM_SET = frozenset(VISIBLE_PLATFORM_CODES)


def is_visible_platform(value: str | None) -> bool:
    return str(value or "").strip().lower() in VISIBLE_PLATFORM_SET


def platform_scope(column: str = "platform") -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", column):
        raise ValueError("invalid platform column")
    values = ", ".join(f"'{code}'" for code in VISIBLE_PLATFORM_CODES)
    return f"{column} IN ({values})"
