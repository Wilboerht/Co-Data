from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import smtplib
import socket
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any

import httpx

from .db import normalize_email_address


class EmailSendError(RuntimeError):
    """Raised when SMTP connection, authentication or delivery fails."""

    def __init__(self, message: str, *, kind: str = "transient") -> None:
        super().__init__(message)
        self.kind = kind


def _allow_plaintext() -> bool:
    return os.getenv("CODATA_SMTP_ALLOW_PLAINTEXT", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _allow_private() -> bool:
    return os.getenv("CODATA_SMTP_ALLOW_PRIVATE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _allowed_smtp_hosts() -> set[str]:
    return {
        item.strip().lower()
        for item in os.getenv("CODATA_SMTP_ALLOWED_HOSTS", "").split(",")
        if item.strip()
    }


def _allowed_from_domains() -> set[str]:
    return {
        item.strip().lower().lstrip("@")
        for item in os.getenv("CODATA_EMAIL_ALLOWED_FROM_DOMAINS", "").split(",")
        if item.strip()
    }


def validate_from_identity(account: dict[str, Any]) -> None:
    try:
        from_email = normalize_email_address(str(account.get("from_email") or ""))
    except ValueError as exc:
        raise EmailSendError("发件邮箱格式不正确", kind="config") from exc
    from_domain = from_email.split("@")[-1]
    username = str(account.get("username") or "").strip()
    allowed = _allowed_from_domains()
    if allowed and from_domain not in allowed:
        raise EmailSendError(
            f"发件邮箱域名 {from_domain} 不在 CODATA_EMAIL_ALLOWED_FROM_DOMAINS 中",
            kind="config",
        )
    if "@" not in username:
        if from_domain in allowed:
            return
        raise EmailSendError(
            "SMTP 用户名不是邮箱地址时，必须配置 CODATA_EMAIL_ALLOWED_FROM_DOMAINS 并包含发件域",
            kind="config",
        )
    try:
        username_email = normalize_email_address(username)
    except ValueError as exc:
        raise EmailSendError("SMTP 登录账号格式不正确", kind="config") from exc
    username_domain = username_email.split("@")[-1]
    if from_email == username_email or from_domain == username_domain:
        return
    raise EmailSendError(
        "发件邮箱必须与 SMTP 登录账号一致或同域；如确需代发，"
        "请在 CODATA_EMAIL_ALLOWED_FROM_DOMAINS 中加入该域名",
        kind="config",
    )


def _validate_host(host: str) -> str:
    host = str(host or "").strip().lower()
    if not host or any(ch in host for ch in " \r\n/:"):
        raise EmailSendError("SMTP 主机格式不正确", kind="config")
    allowed = _allowed_smtp_hosts()
    if allowed and host not in allowed:
        raise EmailSendError(
            f"SMTP 主机 {host} 不在 CODATA_SMTP_ALLOWED_HOSTS 中", kind="config"
        )
    if _allow_private():
        return host
    try:
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(host, None)
        }
    except socket.gaierror as exc:
        raise EmailSendError(f"无法解析 SMTP 主机: {host}", kind="config") from exc
    for address in addresses:
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if parsed.is_private or parsed.is_loopback or parsed.is_link_local:
            raise EmailSendError(
                "SMTP 主机解析到内网地址，已拒绝；如确需内网邮件服务器，"
                "请设置 CODATA_SMTP_ALLOW_PRIVATE=true",
                kind="config",
            )
    return host


def _clean_header(value: str, limit: int = 200) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())[:limit]


def _close_server(server: smtplib.SMTP) -> None:
    try:
        server.quit()
    except (OSError, smtplib.SMTPException):
        try:
            server.close()
        except OSError:
            pass


def _validate_peer(server: smtplib.SMTP) -> None:
    if _allow_private():
        return
    sock = getattr(server, "sock", None)
    if sock is None:
        return
    try:
        address = str(sock.getpeername()[0])
        parsed = ipaddress.ip_address(address)
    except (AttributeError, IndexError, OSError, ValueError) as exc:
        raise EmailSendError("无法确认 SMTP 实际连接地址", kind="config") from exc
    if parsed.is_private or parsed.is_loopback or parsed.is_link_local:
        raise EmailSendError(
            "SMTP 实际连接到内网地址，已拒绝；如确需内网邮件服务器，"
            "请设置 CODATA_SMTP_ALLOW_PRIVATE=true",
            kind="config",
        )


def _open_server(account: dict[str, Any], timeout: int = 15) -> smtplib.SMTP:
    host = _validate_host(str(account.get("host") or ""))
    port = int(account.get("port") or 0)
    if port < 1 or port > 65535:
        raise EmailSendError("SMTP 端口无效", kind="config")
    security = str(account.get("security") or "starttls").strip().lower()
    if security not in {"ssl", "starttls", "none"}:
        raise EmailSendError("SMTP 加密方式无效", kind="config")
    if security == "none" and not _allow_plaintext():
        raise EmailSendError(
            "未启用明文 SMTP；如需连接无加密的邮件服务器，"
            "请设置 CODATA_SMTP_ALLOW_PLAINTEXT=true",
            kind="config",
        )
    context = ssl.create_default_context()
    server: smtplib.SMTP | None = None
    try:
        if security == "ssl":
            server = smtplib.SMTP_SSL(
                host, port, timeout=timeout, context=context
            )
            _validate_peer(server)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
            _validate_peer(server)
            server.ehlo()
            if security == "starttls":
                server.starttls(context=context)
                server.ehlo()
    except EmailSendError:
        if server is not None:
            _close_server(server)
        raise
    except (OSError, smtplib.SMTPException) as exc:
        if server is not None:
            _close_server(server)
        raise EmailSendError(f"连接 SMTP 失败: {exc}") from exc
    return server


MICROSOFT_SMTP_HOST = "smtp.office365.com"
MICROSOFT_SMTP_SCOPE = "https://outlook.office365.com/.default"
GUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()


def validate_microsoft_oauth_account(account: dict[str, Any]) -> None:
    method = str(account.get("auth_method") or "password").strip().lower()
    if method == "password":
        return
    if method != "microsoft_oauth":
        raise EmailSendError("SMTP 认证方式无效", kind="config")
    if str(account.get("host") or "").strip().lower() != MICROSOFT_SMTP_HOST:
        raise EmailSendError(
            "Microsoft OAuth 只允许连接 smtp.office365.com", kind="config"
        )
    if str(account.get("security") or "").strip().lower() != "starttls":
        raise EmailSendError("Microsoft 365 必须使用 STARTTLS", kind="config")
    if int(account.get("port") or 0) != 587:
        raise EmailSendError("Microsoft 365 OAuth 必须使用 587 端口", kind="config")
    for field, label in (
        ("oauth_tenant_id", "租户 ID"),
        ("oauth_client_id", "客户端 ID"),
    ):
        if not GUID_PATTERN.fullmatch(str(account.get(field) or "").strip()):
            raise EmailSendError(f"Microsoft {label}必须是有效 GUID", kind="config")
    try:
        normalize_email_address(account.get("username"))
    except ValueError as exc:
        raise EmailSendError("Microsoft OAuth 用户名必须是发件邮箱", kind="config") from exc


def get_smtp_credential(account: dict[str, Any], client_secret: str) -> str:
    if str(account.get("auth_method") or "password") == "password":
        return client_secret
    validate_microsoft_oauth_account(account)
    tenant_id = str(account["oauth_tenant_id"]).strip()
    client_id = str(account["oauth_client_id"]).strip()
    secret_hash = hashlib.sha256(client_secret.encode("utf-8")).hexdigest()
    key = (tenant_id.lower(), client_id.lower(), secret_hash)
    now = time.monotonic()
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and cached[1] > now:
            return cached[0]
    url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    try:
        with httpx.Client(
            timeout=15,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            response = client.post(
                url,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": MICROSOFT_SMTP_SCOPE,
                    "grant_type": "client_credentials",
                },
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise EmailSendError(f"获取 Microsoft 访问令牌失败: {exc}") from exc
    if response.status_code != 200:
        kind = "auth" if response.status_code in {400, 401, 403} else "transient"
        detail = ""
        try:
            payload = response.json()
            detail = str(payload.get("error_description") or payload.get("error") or "")
        except ValueError:
            pass
        message = f"获取 Microsoft 访问令牌失败: HTTP {response.status_code}"
        if detail:
            message = f"{message}（{_clean_header(detail, 300)}）"
        raise EmailSendError(message, kind=kind)
    try:
        payload = response.json()
        token = str(payload.get("access_token") or "").strip()
        expires_in = int(payload.get("expires_in") or 3600)
    except (ValueError, TypeError) as exc:
        raise EmailSendError("Microsoft 令牌响应格式无效", kind="config") from exc
    if not token:
        raise EmailSendError("Microsoft 令牌响应缺少 access_token", kind="config")
    with _TOKEN_LOCK:
        _TOKEN_CACHE[key] = (
            token,
            time.monotonic() + max(60, min(expires_in - 300, 3600)),
        )
    return token


def _login(server: smtplib.SMTP, account: dict[str, Any], password: str) -> None:
    validate_microsoft_oauth_account(account)
    try:
        if str(account.get("auth_method") or "password") == "microsoft_oauth":
            username = normalize_email_address(account.get("username"))
            server.auth(
                "XOAUTH2",
                lambda _challenge=None: (
                    f"user={username}\x01auth=Bearer {password}\x01\x01"
                ),
                initial_response_ok=True,
            )
        else:
            server.login(str(account.get("username") or ""), password)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailSendError(
            "SMTP 认证失败，请检查用户名、授权码/应用密码或 OAuth 配置；"
            "部分企业邮箱需要开启 SMTP 或使用客户端专用密码",
            kind="auth",
        ) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailSendError(f"SMTP 登录失败: {exc}") from exc


def test_smtp(
    account: dict[str, Any],
    password: str,
    *,
    send_test_to: str = "",
    timeout: int = 15,
) -> dict[str, Any]:
    validate_from_identity(account)
    server = _open_server(account, timeout=timeout)
    try:
        _login(server, account, password)
        if send_test_to:
            recipient = normalize_email_address(send_test_to)
            message = EmailMessage()
            message["Subject"] = "Co-data SMTP 测试"
            message["From"] = formataddr(
                (
                    _clean_header(str(account.get("from_name") or "")),
                    normalize_email_address(str(account.get("from_email") or "")),
                )
            )
            message["To"] = recipient
            message["Date"] = formatdate(localtime=True)
            message["Message-ID"] = make_msgid(
                domain=normalize_email_address(
                    str(account.get("from_email") or "")
                ).split("@")[-1]
            )
            message.set_content("这是一封来自 Co-data 的 SMTP 连接测试邮件。")
            server.send_message(message)
    except EmailSendError:
        raise
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        raise EmailSendError(f"SMTP 测试失败: {exc}") from exc
    finally:
        _close_server(server)
    return {"ok": True, "sent_test": bool(send_test_to)}


def send_plain_email(
    account: dict[str, Any],
    password: str,
    *,
    to: str,
    subject: str,
    body: str,
    html_body: str | None = None,
    message_id: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> str:
    validate_from_identity(account)
    recipient = normalize_email_address(to)
    from_email = normalize_email_address(str(account.get("from_email") or ""))
    message = EmailMessage()
    message["Subject"] = _clean_header(subject, 200)
    message["From"] = formataddr(
        (_clean_header(str(account.get("from_name") or "")), from_email)
    )
    message["To"] = recipient
    message["Date"] = formatdate(localtime=True)
    reply_to = str(account.get("reply_to") or "").strip()
    if reply_to:
        message["Reply-To"] = normalize_email_address(reply_to)
    if message_id is not None and (
        not message_id.strip() or "\r" in message_id or "\n" in message_id
    ):
        raise EmailSendError("Message-ID 格式无效", kind="config")
    message["Message-ID"] = message_id or make_msgid(domain=from_email.split("@")[-1])
    for name, value in (headers or {}).items():
        cleaned_name = _clean_header(name, 80)
        cleaned_value = _clean_header(value, 1000)
        if cleaned_name and cleaned_value:
            message[cleaned_name] = cleaned_value
    message.set_content(body)
    if html_body:
        message.add_alternative(html_body, subtype="html")
    server = _open_server(account, timeout=timeout)
    try:
        _login(server, account, password)
        try:
            server.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            kind = "unknown"
            if isinstance(exc, smtplib.SMTPRecipientsRefused):
                kind = "permanent"
            elif isinstance(exc, smtplib.SMTPResponseException):
                kind = "permanent" if int(exc.smtp_code or 0) >= 500 else "transient"
            raise EmailSendError(f"发送失败: {exc}", kind=kind) from exc
    finally:
        _close_server(server)
    return str(message["Message-ID"])
