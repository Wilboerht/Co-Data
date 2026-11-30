from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote

ACCENT_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize_accent(value: Any) -> str:
    text = str(value or "").strip()
    return text.lower() if ACCENT_PATTERN.match(text) else "#1c1917"


def signature_logo_url(signature: dict[str, Any], public_url: str) -> str:
    path = str(signature.get("logo_path") or "").strip()
    base = str(public_url or "").rstrip("/")
    if not path or not base:
        return ""
    version = quote(str(signature.get("updated_at") or ""), safe="")
    return f"{base}/api/email/signature/logo?v={version}"


def render_signature_text(signature: dict[str, Any]) -> str:
    lines = []
    brand = str(signature.get("brand_name") or "").strip()
    tagline = str(signature.get("tagline") or "").strip()
    website = str(signature.get("website") or "").strip()
    email = str(signature.get("contact_email") or "").strip()
    phone = str(signature.get("contact_phone") or "").strip()
    wechat = str(signature.get("contact_wechat") or "").strip()
    address = str(signature.get("address") or "").strip()
    footer = str(signature.get("footer_text") or "").strip()
    if brand:
        lines.append(brand)
    if tagline:
        lines.append(tagline)
    if website:
        lines.append(f"中国官网：{website}")
    contact = " · ".join(item for item in (email, phone) if item)
    if contact:
        lines.append(f"联系：{contact}")
    if wechat:
        lines.append(f"微信：{wechat}")
    if address:
        lines.append(address)
    if footer:
        lines.append(footer)
    return "--\n" + "\n".join(lines) if lines else ""


def _signature_html(signature: dict[str, Any], logo_url: str) -> str:
    brand = html.escape(str(signature.get("brand_name") or "").strip())
    tagline = html.escape(str(signature.get("tagline") or "").strip()).replace(
        "\n", "<br>"
    )
    website = str(signature.get("website") or "").strip()
    email = str(signature.get("contact_email") or "").strip()
    phone = html.escape(str(signature.get("contact_phone") or "").strip())
    wechat = html.escape(str(signature.get("contact_wechat") or "").strip())
    address = html.escape(str(signature.get("address") or "").strip()).replace(
        "\n", "<br>"
    )
    footer = html.escape(str(signature.get("footer_text") or "").strip()).replace(
        "\n", "<br>"
    )
    accent = normalize_accent(signature.get("accent_color"))

    contact_parts: list[str] = []
    if website:
        safe_website = html.escape(website, quote=True)
        contact_parts.append(
            '中国官网：<a href="'
            + safe_website
            + f'" style="color:{accent};text-decoration:none;word-break:break-all;">'
            + html.escape(website)
            + "</a>"
        )
    if email:
        safe_email = html.escape(email, quote=True)
        contact_parts.append(
            '邮箱：<a href="mailto:'
            + safe_email
            + f'" style="color:{accent};text-decoration:none;">'
            + html.escape(email)
            + "</a>"
        )
    if phone:
        contact_parts.append(f"电话：{phone}")
    if wechat:
        contact_parts.append(f"微信：{wechat}")

    details: list[str] = []
    if not logo_url and brand:
        details.append(
            '<div style="margin:0 0 4px 0;font-size:16px;line-height:1.4;'
            f'font-weight:600;color:#1c1917;">{brand}</div>'
        )
    if tagline:
        details.append(
            '<div style="margin:0 0 6px 0;font-size:13px;line-height:1.5;'
            f'color:#57534e;">{tagline}</div>'
        )
    if contact_parts:
        details.append(
            '<div style="font-size:12px;line-height:1.8;color:#57534e;">'
            + " &nbsp;·&nbsp; ".join(contact_parts)
            + "</div>"
        )
    if address:
        details.append(
            '<div style="margin-top:5px;font-size:12px;line-height:1.6;'
            f'color:#78716c;">{address}</div>'
        )
    if footer:
        details.append(
            '<div style="margin-top:5px;font-size:11px;line-height:1.6;'
            f'color:#a8a29e;">{footer}</div>'
        )
    if logo_url and not details and brand:
        details.append(
            '<div style="font-size:13px;line-height:1.5;color:#57534e;">'
            f"{brand}</div>"
        )

    if logo_url:
        content = (
            '<table role="presentation" width="100%" cellpadding="0" '
            'cellspacing="0" border="0"><tr>'
            '<td width="100" valign="middle" style="width:100px;padding:0 18px 0 0;">'
            f'<img src="{html.escape(logo_url, quote=True)}" '
            f'alt="{brand or "公司 Logo"}" width="100" '
            'style="display:block;width:100px;max-width:100%;height:auto;'
            'border:0;margin:0;">'
            "</td>"
            '<td valign="middle">' + "".join(details) + "</td>"
            "</tr></table>"
        )
    else:
        content = "".join(details)

    return f'<div style="margin-top:26px;">{content}</div>'


def _body_to_html(body: str) -> str:
    text = str(body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    paragraphs = [part for part in re.split(r"\n\s*\n", text) if part.strip()]
    return "".join(
        '<p style="margin:0 0 16px 0;">'
        + html.escape(part.strip()).replace("\n", "<br>")
        + "</p>"
        for part in paragraphs
    )


def compose_email_bodies(
    *,
    body: str,
    signature: dict[str, Any] | None,
    public_url: str,
    unsubscribe_url: str,
    contact: str,
    logo_url: str | None = None,
) -> tuple[str, str | None]:
    text = str(body or "").rstrip()
    signature_enabled = bool(signature and signature.get("enabled"))
    if signature_enabled:
        signature_text = render_signature_text(signature or {})
        if signature_text:
            text += "\n\n" + signature_text
    if unsubscribe_url:
        text += (
            "\n\n---\n如不希望再收到此类邮件，请点击退订："
            + unsubscribe_url
        )
    else:
        text += "\n\n---\n如不希望再收到此类邮件，请直接回复本邮件退订。"

    if not signature_enabled:
        return text, None

    resolved_logo_url = (
        signature_logo_url(signature or {}, public_url)
        if logo_url is None
        else logo_url
    )
    signature_html = _signature_html(signature or {}, resolved_logo_url)
    if unsubscribe_url:
        unsubscribe_html = (
            '<div style="margin-top:22px;padding-top:14px;'
            'border-top:1px solid #e7e5e4;">'
            '<p style="margin:0;font-size:12px;line-height:1.6;color:#78716c;">'
            "如不希望再收到此类邮件，"
            f'<a href="{html.escape(unsubscribe_url, quote=True)}" '
            'style="color:#57534e;text-decoration:underline;">点击退订</a>。</p></div>'
        )
    else:
        unsubscribe_html = (
            '<div style="margin-top:22px;padding-top:14px;'
            'border-top:1px solid #e7e5e4;">'
            '<p style="margin:0;font-size:12px;line-height:1.6;color:#78716c;">'
            "如不希望再收到此类邮件，请直接回复本邮件退订。</p></div>"
        )
    body_html = _body_to_html(body)
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;padding:0;background:#f5f5f4;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" style="background:#f5f5f4;"><tr><td align="center" '
        'style="padding:24px 12px;">'
        '<table role="presentation" width="600" cellpadding="0" cellspacing="0" '
        'border="0" style="width:100%;max-width:600px;background:#ffffff;'
        'border-radius:12px;"><tr><td style="padding:28px;'
        'font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Arial,sans-serif;'
        'font-size:14px;line-height:1.65;color:#292524;">'
        + body_html
        + signature_html
        + unsubscribe_html
        + "</td></tr></table></td></tr></table></body></html>"
    )
    return text, document
