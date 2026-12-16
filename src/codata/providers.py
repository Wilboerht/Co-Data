from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .api import DataFlowAPI, RnoteAPI, XHS_COST
from .client import DataFlowClient, ProviderError, RnoteClient
from .config import Settings
from .normalize import as_int, normalize_rnote_user, normalize_search_item, normalize_user_info
from .normalize_platform import normalize_user_search_item_platform
from .platforms import PlatformProviderRuntime, Price, Registry, load_registry
from .storage import as_items, unwrap_data


@dataclass(frozen=True)
class SearchResponse:
    payload: Any
    items: list[dict[str, Any]]
    state: dict[str, str]
    has_more: bool | None = None


@dataclass(frozen=True)
class BalanceResponse:
    remaining_native: Decimal | None
    currency: str
    remaining_tokens: int | None
    text: str


class Provider:
    provider_id = ""
    label = ""
    platform = "xhs"
    supports_balance = True
    supports_user_search = False
    supports_share_link = False
    supports_share_text_profile = False
    supports_profile_by_id = False
    supports_link_extraction = False
    search_page_size = 20
    search_path = ""
    user_path = ""
    user_search_path = ""
    share_link_path = ""
    search_cost_tokens = 0
    user_cost_tokens = 0
    user_search_cost_tokens = 0
    share_link_cost_tokens = 0
    search_price: Price | None = None
    user_price: Price | None = None
    user_search_price: Price | None = None
    share_link_price: Price | None = None
    share_link_path_configured = False

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        raise NotImplementedError

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        raise NotImplementedError

    def user(self, user_id: str, profile_url: str = "") -> Any:
        raise NotImplementedError

    def user_by_id(self, user_id: str) -> Any:
        return self.user(user_id)

    def resolve_share_link(self, url: str) -> dict[str, Any]:
        raise NotImplementedError

    def resolve_links(self, text: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def balance(self) -> BalanceResponse:
        raise NotImplementedError

    def normalize_search(self, item: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
        return normalize_search_item(item)

    def normalize_user_search_item(self, item: Any) -> dict[str, Any]:
        return normalize_user_search_item_platform(item, self.platform)

    def normalize_user(self, payload: Any, user_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class DataFlowProvider(Provider):
    provider_id = "dataflow"
    label = "DataFlow"

    def __init__(self, settings: Settings, option: PlatformProviderRuntime, platform: str = "xhs") -> None:
        self.settings = settings
        self.option = option
        self.provider = option.provider
        self.platform = platform
        self.search_path = option.search.path
        self.user_path = option.user.path
        self.user_search_path = option.user_search.path
        self.share_link_path = option.share_link.path
        self.share_link_path_configured = bool(option.share_link_configured)
        self.search_price = option.search.price
        self.user_price = option.user.price
        self.user_search_price = option.user_search.price
        self.share_link_price = option.share_link.price
        self.search_cost_tokens = option.search.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.user_cost_tokens = option.user.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.user_search_cost_tokens = option.user_search.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.share_link_cost_tokens = option.share_link.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.client = DataFlowClient(settings, self.provider)
        self.api = DataFlowAPI(self.client)

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        params: dict[str, Any] = {"keyword": keyword, "page": page}
        if state.get("search_id"):
            params["search_id"] = state["search_id"]
        payload = self.client.get(
            self.search_path,
            params,
            cost=self.search_cost_tokens,
        )
        next_state: dict[str, str] = {}
        for candidate in (payload, payload.get("data") if isinstance(payload, dict) else None):
            if isinstance(candidate, dict):
                value = candidate.get("search_id") or candidate.get("searchId")
                if value:
                    next_state["search_id"] = str(value)
                    break
        return SearchResponse(
            payload=payload, items=as_items(payload), state=next_state
        )

    def user(self, user_id: str, profile_url: str = "") -> Any:
        return self.client.get(
            self.user_path,
            {"userId": user_id},
            cost=self.user_cost_tokens,
        )

    def balance(self) -> BalanceResponse:
        payload = self.client.get(self.provider.balance_path, cost=0)
        data = unwrap_data(payload)
        if not isinstance(data, dict) or data.get("remaining_calls") is None:
            return BalanceResponse(None, "token", None, "余额接口未返回剩余额度")
        remaining = as_int(data.get("remaining_calls"))
        return BalanceResponse(
            Decimal(remaining),
            "token",
            remaining,
            f"剩余 {remaining} token（后台约 10 分钟刷新一次）",
        )

    def normalize_user(self, payload: Any, user_id: str) -> dict[str, Any]:
        return normalize_user_info(payload, user_id=user_id)

    def close(self) -> None:
        self.client.close()


class LegacyDataFlowProvider(Provider):
    provider_id = "dataflow"
    label = "DataFlow"
    search_cost_tokens = XHS_COST
    user_cost_tokens = XHS_COST
    search_price = Price(Decimal(XHS_COST), "token")
    user_price = Price(Decimal(XHS_COST), "token")

    def __init__(self, api: Any, platform: str = "xhs") -> None:
        self.api = api
        self.platform = platform
        cost = int(getattr(api, "xhs_cost", XHS_COST))
        self.search_cost_tokens = cost
        self.user_cost_tokens = cost
        self.search_price = Price(Decimal(cost), "token")
        self.user_price = Price(Decimal(cost), "token")

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        payload = self.api.xhs_search(keyword, page)
        return SearchResponse(payload=payload, items=as_items(payload), state={})

    def user(self, user_id: str, profile_url: str = "") -> Any:
        return self.api.xhs_user(user_id)

    def balance(self) -> BalanceResponse:
        payload = self.api.balance()
        data = unwrap_data(payload)
        if not isinstance(data, dict) or data.get("remaining_calls") is None:
            return BalanceResponse(None, "token", None, "余额接口未返回剩余额度")
        remaining = as_int(data.get("remaining_calls"))
        return BalanceResponse(
            Decimal(remaining),
            "token",
            remaining,
            f"剩余 {remaining} token（后台约 10 分钟刷新一次）",
        )

    def normalize_user(self, payload: Any, user_id: str) -> dict[str, Any]:
        return normalize_user_info(payload, user_id=user_id)

    def close(self) -> None:
        client = getattr(self.api, "client", None)
        if client is not None and hasattr(client, "close"):
            client.close()


class RnoteProvider(Provider):
    provider_id = "rnote"
    label = "Rnote"
    supports_user_search = True

    def __init__(self, settings: Settings, option: PlatformProviderRuntime, platform: str = "xhs") -> None:
        self.settings = settings
        self.option = option
        self.provider = option.provider
        self.platform = platform
        self.search_path = option.search.path
        self.user_path = option.user.path
        self.user_search_path = option.user_search.path
        self.share_link_path = option.share_link.path
        self.share_link_path_configured = bool(option.share_link_configured)
        self.search_price = option.search.price
        self.user_price = option.user.price
        self.user_search_price = option.user_search.price
        self.share_link_price = option.share_link.price
        self.search_cost_tokens = option.search.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.user_cost_tokens = option.user.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.user_search_cost_tokens = option.user_search.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.share_link_cost_tokens = option.share_link.price.tokens(
            Decimal(str(settings.usd_cny)), Decimal(str(settings.token_cny))
        )
        self.client = RnoteClient(settings, self.provider)
        self.api = RnoteAPI(self.client)

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        payload = self.api.search_notes(
            keyword,
            page=page,
            search_id=state.get("search_id"),
            search_session_id=state.get("search_session_id"),
            path=self.search_path,
            cost=self.search_cost_tokens,
        )
        return SearchResponse(
            payload=payload,
            items=as_items(payload),
            state=self._pagination(payload),
            has_more=self._has_more(payload),
        )

    @staticmethod
    def _has_more(payload: Any) -> bool | None:
        candidates: list[Any] = [payload]
        if isinstance(payload, dict):
            data = payload.get("data")
            candidates.append(data)
            if isinstance(data, dict):
                candidates.append(data.get("data"))
        for item in candidates:
            if isinstance(item, dict) and "next_page" in item:
                return bool(item.get("next_page"))
        return None

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        state = state or {}
        payload = self.api.search_users(
            keyword,
            page=page,
            search_id=state.get("search_id"),
            path=self.user_search_path or "/api/v2/crawler/search/users",
            cost=self.user_search_cost_tokens,
        )
        return SearchResponse(
            payload=payload,
            items=as_items(payload),
            state=self._pagination(payload),
            has_more=self._has_more(payload),
        )

    @staticmethod
    def _pagination(payload: Any) -> dict[str, str]:
        candidates: list[Any] = [payload]
        if isinstance(payload, dict):
            candidates.append(payload.get("data"))
            data = payload.get("data")
            if isinstance(data, dict):
                candidates.append(data.get("data"))
        for item in candidates:
            if not isinstance(item, dict):
                continue
            if item.get("search_id") or item.get("search_session_id"):
                return {
                    "search_id": str(item.get("search_id") or ""),
                    "search_session_id": str(item.get("search_session_id") or ""),
                }
        return {}

    def user(self, user_id: str, profile_url: str = "") -> Any:
        return self.api.user(
            user_id,
            path=self.user_path,
            cost=self.user_cost_tokens,
        )

    def balance(self) -> BalanceResponse:
        payload = self.api.balance()
        data = unwrap_data(payload)
        if not isinstance(data, dict):
            return BalanceResponse(None, "USD", None, "余额接口未返回余额")
        raw = data.get("balance")
        if raw is None and isinstance(data.get("data"), dict):
            raw = data["data"].get("balance")
        if raw is None:
            return BalanceResponse(None, "USD", None, "余额接口未返回余额")
        try:
            remaining = Decimal(str(raw))
        except (InvalidOperation, ValueError):
            return BalanceResponse(None, "USD", None, f"余额格式异常: {raw}")
        token_value = (
            remaining * Decimal(str(self.settings.usd_cny)) / Decimal(str(self.settings.token_cny))
            if self.settings.token_cny > 0
            else Decimal(0)
        )
        return BalanceResponse(
            remaining,
            "USD",
            int(token_value),
            f"剩余 ${remaining.quantize(Decimal('0.000001'))}（约 {int(token_value)} token）",
        )

    def normalize_user(self, payload: Any, user_id: str) -> dict[str, Any]:
        return normalize_rnote_user(payload, user_id=user_id)

    def close(self) -> None:
        self.client.close()


def build_provider(
    settings: Settings,
    option: PlatformProviderRuntime,
    platform: str = "xhs",
) -> Provider:
    if option.provider.adapter == "dataflow":
        return DataFlowProvider(settings, option, platform)
    if option.provider.adapter == "rnote":
        return RnoteProvider(settings, option, platform)
    from .providers_multi import build_multi_provider

    provider = build_multi_provider(settings, option, platform)
    if provider is not None:
        return provider
    raise ProviderError(None, f"不支持的服务商适配器: {option.provider.adapter}")


def resolve_provider(
    settings: Settings,
    platform: str,
    requested: str | None,
    api: Any | None = None,
) -> tuple[Provider, PlatformProviderRuntime | None]:
    if api is not None:
        return LegacyDataFlowProvider(api, platform), None
    registry: Registry = load_registry(settings)
    option = registry.resolve(platform, requested)
    return build_provider(settings, option, platform), option


def provider_options(settings: Settings, platform: str = "xhs") -> list[PlatformProviderRuntime]:
    return load_registry(settings).options(platform)
