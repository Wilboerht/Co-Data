from __future__ import annotations

import time
from typing import Any, Callable

from .client import ProviderError
from .db import Database
from .providers import Provider, SearchResponse


def provider_call_cost(
    provider: Provider, kind: str, *, fallback: bool = True
) -> dict[str, Any]:
    client = provider.client
    attempts = max(1, int(getattr(client, "last_attempts", 0) or 1))
    if kind == "search_users":
        unit_tokens = getattr(provider, "user_search_cost_tokens", None)
        if unit_tokens is None:
            unit_tokens = provider.search_cost_tokens
        price = getattr(provider, "user_search_price", None) or provider.search_price
    elif kind == "share_link":
        unit_tokens = getattr(provider, "share_link_cost_tokens", None)
        if unit_tokens is None:
            unit_tokens = provider.user_cost_tokens
        price = getattr(provider, "share_link_price", None) or provider.user_price
    elif kind.startswith("search"):
        unit_tokens = provider.search_cost_tokens
        price = provider.search_price
    else:
        unit_tokens = provider.user_cost_tokens
        price = provider.user_price
    reported = int(getattr(client, "last_cost", 0) or 0)
    cost_known = getattr(client, "last_cost_known", None)
    tokens = reported
    if tokens <= 0 and fallback and cost_known is not True:
        tokens = unit_tokens * attempts
    if price is None:
        native = 0.0
    elif cost_known is True:
        native = (
            float(price.amount) * (tokens / unit_tokens)
            if (unit_tokens or 0) > 0 and tokens > 0
            else 0.0
        )
    elif reported > 0 or fallback:
        native = float(price.amount) * attempts
    else:
        native = 0.0
    return {
        "tokens": tokens,
        "attempts": attempts,
        "native": native,
        "currency": price.unit if price is not None else "token",
    }


def call_provider(
    db: Database,
    provider: Provider,
    kind: str,
    fn: Callable[[], Any],
    *,
    params: dict[str, Any],
    round_id: int | None,
    label: str,
    job_id: int | None = None,
) -> Any:
    started = time.perf_counter()
    if kind == "search_users":
        path = getattr(provider, "user_search_path", "") or provider.search_path
    elif kind == "share_link":
        path = getattr(provider, "share_link_path", "") or provider.user_path
    elif kind.startswith("search"):
        path = provider.search_path
    else:
        path = provider.user_path
    try:
        result = fn()
    except Exception as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        cost = provider_call_cost(provider, kind)
        payload = exc.payload if isinstance(exc, ProviderError) else None
        raw_file = db.save_raw(f"{label}_error", payload) if payload is not None else None
        db.log_api_call(
            round_id,
            provider.platform,
            kind,
            params,
            raw_file,
            getattr(exc, "code", None) or getattr(exc, "status", None),
            0,
            duration_ms,
            path=path,
            job_id=job_id,
            provider=provider.provider_id,
            cost_native=cost["native"],
            cost_currency=cost["currency"],
            estimated_cost=cost["tokens"],
            attempt=cost["attempts"],
            status="error",
            error=str(exc)[:1000],
        )
        raise
    duration_ms = int((time.perf_counter() - started) * 1000)
    cost = provider_call_cost(provider, kind)
    payload = result.payload if isinstance(result, SearchResponse) else result
    raw_file = db.save_raw(label, payload)
    code = payload.get("code") if isinstance(payload, dict) else None
    db.log_api_call(
        round_id,
        provider.platform,
        kind,
        params,
        raw_file,
        code if code is not None else 200,
        cost["tokens"],
        duration_ms,
        path=path,
        job_id=job_id,
        provider=provider.provider_id,
        cost_native=cost["native"],
        cost_currency=cost["currency"],
        estimated_cost=cost["tokens"],
        attempt=cost["attempts"],
    )
    return result
