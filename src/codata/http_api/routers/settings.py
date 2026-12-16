from __future__ import annotations

from fastapi import APIRouter
from ..common import (
    Any,
    COOPERATION_ATTACHMENT_CATEGORIES,
    COOPERATION_STATUS_DEFS,
    Database,
    DataflowTokenRequest,
    Depends,
    ENV_PATH,
    EmailPublicUrlRequest,
    HTTPException,
    LEAD_IDENTITY_DEFS,
    LEAD_SOURCE_CODES,
    LEAD_SOURCE_LABELS,
    LEAD_STATUS_DEFS,
    PLATFORM_LABELS,
    PlatformConfigError,
    VISIBLE_PLATFORM_CODES,
    ProviderTokenRequest,
    Request,
    RnoteTokenRequest,
    STATUS_DEFS,
    _client_ip,
    _enforce_action_limit,
    _fetch_balance,
    _fetch_extra_balance,
    _public_error,
    _round_names_visible,
    _settings_payload,
    _plaintext_smtp_allowed,
    valid_public_url,
    build_provider,
    get_db,
    load_registry,
    load_settings,
    os,
    replace,
    require_admin,
    require_collector,
    serialized_settings_update,
    set_key,
    settings,
)
from ..common import get_settings, set_settings

router = APIRouter()


@router.get("/api/meta")
def api_meta() -> dict[str, Any]:
    return {
        "statuses": STATUS_DEFS,
        "default_status": "pending",
        "cooperation_statuses": COOPERATION_STATUS_DEFS,
        "cooperation_attachment_categories": [
            {"code": code, "label": label}
            for code, label in COOPERATION_ATTACHMENT_CATEGORIES.items()
        ],
        "lead_statuses": LEAD_STATUS_DEFS,
        "lead_identity_statuses": LEAD_IDENTITY_DEFS,
        "lead_sources": [
            {"code": code, "label": LEAD_SOURCE_LABELS[code]} for code in LEAD_SOURCE_CODES
        ],
        "platforms": [
            {"code": code, "label": label}
            for code, label in PLATFORM_LABELS.items()
            if code in VISIBLE_PLATFORM_CODES
        ],
    }

@router.get("/api/settings")
def api_settings(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not _round_names_visible():
        return {
            "host": "",
            "token_configured": False,
            "rnote_host": "",
            "rnote_token_configured": False,
            "output_dir": "",
            "cache_days": 0,
            "xhs_cost": 0,
            "douyin_cost": 0,
            "token_cny": 0,
            "usd_cny": 0,
            "credentials_ok": False,
            "providers": [],
            "platforms": [],
            "default_provider": None,
            "email_public_url": settings.public_url,
            "email_public_url_valid": valid_public_url(settings.public_url),
            "email_smtp_allow_plaintext": _plaintext_smtp_allowed(),
        }
    return _settings_payload(include_paths=bool(user and user.get("role") == "admin"))

@router.put("/api/settings/dataflow-token")
@serialized_settings_update
def update_dataflow_token(
    payload: DataflowTokenRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(400, "访问令牌不能为空")
    if len(token) > 4000:
        raise HTTPException(400, "访问令牌过长")
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise HTTPException(400, "访问令牌不能包含换行或控制字符")

    candidate = replace(get_settings(), token=token)
    balance = None
    if payload.verify:
        if not candidate.host:
            raise HTTPException(400, "请先配置 DATAFLOW_HOST 再验证令牌")
        try:
            balance = _fetch_balance(candidate)
        except Exception as exc:
            raise HTTPException(400, f"令牌验证失败：{_public_error(exc)}") from exc
        if (
            isinstance(balance, dict)
            and balance.get("remaining") is None
            and balance.get("remaining_native") is None
        ):
            raise HTTPException(400, "令牌验证失败：余额接口未返回有效余额")

    try:
        set_key(str(ENV_PATH), "DATAFLOW_TOKEN", token, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, f"保存访问令牌失败：{exc}") from exc
    os.environ["DATAFLOW_TOKEN"] = token
    set_settings(candidate)
    db.audit(admin["id"], "settings.dataflow_token_updated", "dataflow", _client_ip(request), request.headers.get("user-agent", ""))
    return {**_settings_payload(include_paths=True), "balance": balance}

@router.put("/api/settings/rnote-token")
@serialized_settings_update
def update_rnote_token(
    payload: RnoteTokenRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(400, "访问令牌不能为空")
    if len(token) > 4000:
        raise HTTPException(400, "访问令牌过长")
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise HTTPException(400, "访问令牌不能包含换行或控制字符")

    candidate = replace(get_settings(), rnote_api_key=token)
    balance = None
    if payload.verify:
        try:
            balance = _fetch_balance(candidate, "rnote")
        except Exception as exc:
            raise HTTPException(400, f"令牌验证失败：{_public_error(exc)}") from exc
        if (
            isinstance(balance, dict)
            and balance.get("remaining") is None
            and balance.get("remaining_native") is None
        ):
            raise HTTPException(400, "令牌验证失败：余额接口未返回有效余额")

    try:
        set_key(str(ENV_PATH), "RNOTE_API_KEY", token, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, f"保存访问令牌失败：{exc}") from exc
    os.environ["RNOTE_API_KEY"] = token
    set_settings(candidate)
    db.audit(
        admin["id"],
        "settings.rnote_token_updated",
        "rnote",
        _client_ip(request),
        request.headers.get("user-agent", ""),
    )
    return {**_settings_payload(include_paths=True), "balance": balance}

@router.put("/api/settings/providers/{provider_id}/token")
@serialized_settings_update
def update_provider_token(
    provider_id: str,
    payload: ProviderTokenRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(400, "访问令牌不能为空")
    if len(token) > 4000:
        raise HTTPException(400, "访问令牌过长")
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise HTTPException(400, "访问令牌不能包含换行或控制字符")
    try:
        registry = load_registry(settings)
        provider = registry.provider(provider_id)
    except PlatformConfigError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not provider.api_key_env:
        raise HTTPException(400, "该服务商不支持在设置页更新令牌")
    verified = False
    balance = None
    if payload.verify:
        try:
            candidate_settings = load_settings(require_credentials=False)
            candidate_registry = load_registry(
                candidate_settings,
                credential_overrides={provider.api_key_env: token},
            )
            option = None
            platform_code = "xhs"
            for platform in candidate_registry.platforms.values():
                if provider_id in platform.providers:
                    option = platform.providers[provider_id]
                    platform_code = platform.code
                    break
            if option is None:
                raise RuntimeError("未找到该服务商的平台配置")
            candidate = build_provider(candidate_settings, option, platform_code)
            try:
                if candidate.supports_balance:
                    result = candidate.balance()
                    if (
                        result.remaining_tokens is None
                        and result.remaining_native is None
                    ):
                        raise RuntimeError("余额接口未返回有效余额")
                    balance = {
                        "remaining": result.remaining_tokens,
                        "remaining_native": float(result.remaining_native)
                        if result.remaining_native is not None
                        else None,
                        "currency": result.currency,
                        "tokens": result.remaining_tokens,
                        "text": result.text,
                    }
                    verified = True
            finally:
                candidate.close()
        except Exception as exc:
            raise HTTPException(400, "令牌校验失败，请检查后重试") from exc
    try:
        set_key(str(ENV_PATH), provider.api_key_env, token, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, "保存访问令牌失败") from exc
    os.environ[provider.api_key_env] = token
    set_settings(load_settings(require_credentials=False))
    db.audit(
        admin["id"],
        "settings.provider_token_updated",
        provider_id,
        _client_ip(request),
        request.headers.get("user-agent", ""),
        details={"verified": verified},
    )
    return {**_settings_payload(include_paths=True), "balance": balance, "verified": verified}

@router.put("/api/settings/email-public-url")
@serialized_settings_update
def update_email_public_url(
    payload: EmailPublicUrlRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    raw = (payload.public_url or "").strip().rstrip("/")
    if raw and not valid_public_url(raw):
        raise HTTPException(
            400,
            "请填写有效的 HTTPS 公网地址，例如 https://codata.example.com（不要包含路径、参数或账号密码）",
        )
    try:
        set_key(str(ENV_PATH), "CODATA_PUBLIC_URL", raw, quote_mode="always")
    except Exception as exc:
        raise HTTPException(500, f"保存对外访问地址失败：{exc}") from exc
    if raw:
        os.environ["CODATA_PUBLIC_URL"] = raw
    else:
        os.environ.pop("CODATA_PUBLIC_URL", None)
    set_settings(replace(get_settings(), public_url=raw))
    db.audit(
        admin["id"],
        "settings.email_public_url_updated",
        "email",
        _client_ip(request),
        request.headers.get("user-agent", ""),
        details={"configured": bool(raw)},
    )
    return _settings_payload(include_paths=True)

@router.get("/api/balance")
def api_balance(
    http_request: Request, provider: str = "dataflow"
) -> dict[str, Any]:
    actor = require_collector(http_request)
    _enforce_action_limit(f"balance:{actor['id']}")
    provider = provider.strip().lower()
    if provider in {"dataflow", "rnote"}:
        if provider == "rnote":
            if not settings.rnote_api_key:
                return {"remaining": None, "text": "未配置 RNOTE_API_KEY", "currency": "USD"}
        elif not settings.host or not settings.token:
            return {"remaining": None, "text": "未配置 Host/Token", "currency": "token"}
        try:
            return _fetch_balance(settings, provider)
        except Exception as exc:
            return {
                "remaining": None,
                "text": f"查询失败：{_public_error(exc)}",
                "currency": "USD" if provider == "rnote" else "token",
            }
    try:
        return _fetch_extra_balance(provider)
    except Exception as exc:
        return {
            "remaining": None,
            "text": f"查询失败：{_public_error(exc)}",
            "currency": "",
        }
