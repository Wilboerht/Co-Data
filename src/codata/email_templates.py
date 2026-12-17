from __future__ import annotations

import re
from typing import Any

VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")

TEMPLATE_VARIABLES = (
    ("nickname", "达人昵称"),
    ("platform", "平台"),
    ("user_id", "平台用户 ID"),
    ("fans", "粉丝数"),
    ("profile_url", "主页链接"),
    ("from_name", "发件人显示名称"),
    ("contact_name", "联系人姓名"),
    ("sender_name", "联系人姓名（未填时回退发件人显示名称）"),
    ("account_name", "发件人显示名称（兼容变量）"),
    ("sender_email", "发件邮箱"),
    ("sender_title", "发件人职位"),
    ("sender_wechat", "发件人微信"),
)


EMPTY_LABEL_LINE = re.compile(
    r"^\s*(?:WeChat|Wechat|微信|Weixin|电话|手机|Tel|Phone|Title|职位)\s*[:：]?\s*$",
    re.IGNORECASE,
)


def render_template(text: str, context: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in context:
            return match.group(0)
        value = context.get(key)
        return "" if value is None else str(value)

    rendered = VARIABLE_PATTERN.sub(replace, str(text or ""))
    lines = rendered.splitlines()
    if not lines:
        return ""
    cleaned = [line for line in lines if not EMPTY_LABEL_LINE.match(line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned))


def sender_context(account: dict[str, Any]) -> dict[str, Any]:
    from_name = str(account.get("from_name") or "").strip()
    contact_name = (
        str(account.get("sender_contact_name") or "").strip() or from_name
    )
    return {
        "from_name": from_name,
        "contact_name": contact_name,
        "sender_name": contact_name,
        "account_name": from_name,
        "sender_email": str(account.get("from_email") or "").strip(),
        "sender_title": str(account.get("sender_title") or "").strip(),
        "sender_wechat": str(account.get("sender_wechat") or "").strip(),
    }


def creator_context(creator: dict[str, Any]) -> dict[str, Any]:
    return {
        "nickname": creator.get("nickname") or "",
        "platform": creator.get("platform") or "",
        "user_id": creator.get("user_id") or "",
        "fans": creator.get("fans") or "",
        "profile_url": creator.get("profile_url") or "",
    }
