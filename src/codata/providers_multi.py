from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urlsplit

from .client import JsonProviderClient, ProviderError
from .config import Settings
from .normalize_platform import (
    normalize_search_item_platform,
    normalize_user_platform,
)
from .platforms import PlatformProviderRuntime
from .providers import BalanceResponse, Provider, SearchResponse
from .storage import as_items, unwrap_data

PLATFORM_MAP = {
    "xhs": "xiaohongshu",
    "douyin": "douyin",
    "bilibili": "bilibili",
    "zhihu": "zhihu",
    "instagram": "instagram",
}


def _find(payload: Any, keys: tuple[str, ...], depth: int = 0) -> Any:
    if depth > 5:
        return None
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if value not in (None, "", []):
                return value
        for value in payload.values():
            if isinstance(value, (dict, list)):
                found = _find(value, keys, depth + 1)
                if found not in (None, "", []):
                    return found
    elif isinstance(payload, list):
        for value in payload[:5]:
            found = _find(value, keys, depth + 1)
            if found not in (None, "", []):
                return found
    return None


def _items(payload: Any) -> list[dict[str, Any]]:
    items = as_items(payload)
    if items:
        return items
    for key in (
        "business_data",
        "results",
        "videos",
        "works",
        "reels",
        "posts",
        "items",
        "users",
        "user_list",
        "userList",
        "aweme_list",
        "awemeList",
        "video_list",
        "data",
    ):
        value = _find(payload, (key,))
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _usd_to_tokens(settings: Any, usd: Decimal) -> int | None:
    token_cny = Decimal(str(getattr(settings, "token_cny", 0) or 0))
    if token_cny <= 0:
        return None
    return int(usd * Decimal(str(settings.usd_cny)) / token_cny)


def _has_more(payload: Any) -> bool | None:
    value = _find(payload, ("hasMore", "has_more", "hasNext", "has_next"))
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


class JsonProvider(Provider):
    adapter = ""
    supports_balance = False

    def __init__(self, settings: Settings, option: PlatformProviderRuntime, platform: str) -> None:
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
        self.client = JsonProviderClient(settings, self.provider)

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        raise NotImplementedError

    def user(self, user_id: str, profile_url: str = "") -> Any:
        raise NotImplementedError

    def normalize_search(self, item: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
        return normalize_search_item_platform(item, self.platform)

    def normalize_user(self, payload: Any, user_id: str) -> dict[str, Any]:
        return normalize_user_platform(self.platform, payload, user_id)

    def balance(self) -> BalanceResponse:
        return BalanceResponse(None, "token", None, f"{self.label} 未提供余额接口")

    def close(self) -> None:
        self.client.close()


class EveryInfraProvider(JsonProvider):
    provider_id = "everyinfra"
    label = "EveryInfra"
    adapter = "everyinfra"
    supports_balance = True
    supports_user_search = True
    supports_profile_by_id = True

    @property
    def supports_link_extraction(self) -> bool:
        return self.platform == "douyin"

    @property
    def search_page_size(self) -> int:
        return 10 if self.platform == "douyin" else 20

    def _call(self, action: str, params: dict[str, Any], cost: int) -> Any:
        return self.client.request(
            "POST",
            self.search_path,
            json_body={
                "platform": PLATFORM_MAP[self.platform],
                "action": action,
                "params": params,
            },
            cost=cost,
        )

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        params: dict[str, Any] = {"keyword": keyword}
        token = state.get("page_token")
        if page > 1 and not token:
            return SearchResponse(payload={}, items=[], state={}, has_more=False)
        # EveryInfra only enables next_page_token when page_token is present,
        # including an empty string on the first page.
        if self.platform == "douyin" or token:
            params["page_token"] = token or ""
        action = "reels_search" if self.platform == "instagram" else "search"
        payload = self._call(action, params, self.search_cost_tokens)
        next_token = _find(payload, ("next_page_token",))
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"page_token": str(next_token)} if next_token else {},
            has_more=bool(next_token),
        )

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        action = "creator_search" if self.platform == "douyin" else "search_users"
        params: dict[str, Any] = {"keyword": keyword}
        if action == "search_users":
            state = state or {}
            token = state.get("page_token")
            if page > 1 and not token:
                return SearchResponse(payload={}, items=[], state={}, has_more=False)
            if token:
                params["page_token"] = token
            payload = self._call(action, params, self.user_search_cost_tokens)
            next_token = _find(payload, ("next_page_token",))
            return SearchResponse(
                payload=payload,
                items=_items(payload),
                state={"page_token": str(next_token)} if next_token else {},
                has_more=bool(next_token),
            )
        payload = self._call(action, params, self.user_search_cost_tokens)
        return SearchResponse(payload=payload, items=_items(payload), state={})

    def user(self, user_id: str, profile_url: str = "") -> Any:
        if self.platform == "zhihu":
            params = {"url": profile_url or f"https://www.zhihu.com/people/{user_id}"}
        elif self.platform == "instagram":
            params = {"username": user_id}
        elif self.platform == "douyin":
            params = {
                "user_id": profile_url
                or (
                    f"https://www.douyin.com/user/{user_id}"
                    if user_id
                    else ""
                )
            }
        else:
            params = {"user_id": user_id or profile_url}
        return self._call("profile", params, self.user_cost_tokens)

    def user_by_id(self, user_id: str) -> Any:
        if self.platform == "douyin":
            return self._call("profile_by_id", {"uid": str(user_id)}, self.user_cost_tokens)
        return self.user(str(user_id))

    def resolve_links(self, text: str) -> list[dict[str, Any]]:
        if self.platform != "douyin":
            raise ValueError("该平台不支持短链/分享文本解析")
        payload = self._call(
            "resolve_links", {"text": str(text)}, self.share_link_cost_tokens
        )
        return _items(payload)

    def balance(self) -> BalanceResponse:
        payload = self.client.request("GET", self.provider.balance_path, cost=0)
        data = unwrap_data(payload)
        balance = _find(data, ("total_usd",))
        if balance is None and isinstance(data, dict):
            nested = data.get("balance")
            if isinstance(nested, dict):
                balance = nested.get("total_usd")
        if balance is None:
            return BalanceResponse(None, "USD", None, "EveryInfra 余额接口未返回余额")
        usd = Decimal(str(balance))
        tokens = _usd_to_tokens(self.settings, usd)
        text = (
            f"剩余 ${usd.quantize(Decimal('0.0001'))}（约 {tokens} token）"
            if tokens is not None
            else f"剩余 ${usd.quantize(Decimal('0.0001'))}"
        )
        return BalanceResponse(usd, "USD", tokens, text)


class TikHubProvider(JsonProvider):
    provider_id = "tikhub"
    label = "TikHub"
    adapter = "tikhub"
    supports_balance = True
    supports_user_search = True
    supports_share_text_profile = True
    supports_profile_by_id = True

    @property
    def supports_share_link(self) -> bool:
        return self.platform == "douyin"

    @property
    def search_page_size(self) -> int:
        return 10 if self.platform == "douyin" else 20

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        if self.platform == "xhs":
            params: dict[str, Any] = {"keyword": keyword, "page": page}
            if state.get("search_id"):
                params["search_id"] = state["search_id"]
            if state.get("search_session_id"):
                params["search_session_id"] = state["search_session_id"]
            payload = self.client.request(
                "GET", self.search_path, params=params, cost=self.search_cost_tokens
            )
            return SearchResponse(
                payload=payload,
                items=_items(payload),
                state={
                    "search_id": str(_find(payload, ("search_id",)) or ""),
                    "search_session_id": str(_find(payload, ("search_session_id",)) or ""),
                },
                has_more=_has_more(payload),
            )
        body = {
            "keyword": keyword,
            "cursor": int(state.get("cursor") or 0),
            "sort_type": "0",
            "publish_time": "0",
            "filter_duration": "0",
            "content_type": "0",
        }
        if state.get("search_id"):
            body["search_id"] = state["search_id"]
        if state.get("backtrace"):
            body["backtrace"] = state["backtrace"]
        payload = self.client.request(
            "POST", self.search_path, json_body=body, cost=self.search_cost_tokens
        )
        cursor = _find(payload, ("cursor",))
        state: dict[str, str] = {}
        if cursor is not None:
            state["cursor"] = str(cursor)
        for key in ("search_id", "backtrace"):
            value = _find(payload, (key,))
            if value:
                state[key] = str(value)
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state=state,
            has_more=_has_more(payload),
        )

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        state = state or {}
        if self.platform == "douyin":
            body: dict[str, Any] = {
                "keyword": keyword,
                "cursor": int(state.get("cursor") or 0),
            }
            if state.get("search_id"):
                body["search_id"] = state["search_id"]
            payload = self.client.request(
                "POST",
                self.user_search_path
                or "/api/v1/douyin/search/fetch_user_search",
                json_body=body,
                cost=self.user_search_cost_tokens,
            )
            cursor = _find(payload, ("cursor",))
            search_id = _find(payload, ("search_id", "searchId"))
            next_state: dict[str, str] = {}
            if cursor is not None:
                next_state["cursor"] = str(cursor)
            if search_id:
                next_state["search_id"] = str(search_id)
            return SearchResponse(
                payload=payload,
                items=_items(payload),
                state=next_state,
                has_more=_has_more(payload),
            )
        params: dict[str, Any] = {"keyword": keyword, "page": page}
        if state.get("search_id"):
            params["search_id"] = state["search_id"]
        payload = self.client.request(
            "GET",
            self.user_search_path
            or "/api/v1/xiaohongshu/app_v2/search_users",
            params=params,
            cost=self.user_search_cost_tokens,
        )
        search_id = _find(payload, ("search_id",))
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"search_id": str(search_id)} if search_id else {},
        )

    def user(self, user_id: str, profile_url: str = "") -> Any:
        if self.platform == "douyin":
            params = {"sec_user_id": user_id}
        elif profile_url and not user_id:
            params = {"share_text": profile_url}
        else:
            params = {"user_id": user_id}
        return self.client.request(
            "GET", self.user_path, params=params, cost=self.user_cost_tokens
        )

    def user_by_id(self, user_id: str) -> Any:
        if self.platform == "douyin":
            return self.client.request(
                "GET",
                "/api/v1/douyin/web/handler_user_profile_v3",
                params={"uid": str(user_id)},
                cost=self.user_cost_tokens,
            )
        return self.user(str(user_id))

    def resolve_share_link(self, url: str) -> dict[str, Any]:
        if self.platform != "douyin":
            raise ValueError("该平台不支持分享链接解析")
        for path, kind, keys in (
            (
                self.share_link_path
                if self.share_link_path_configured
                else "/api/v1/douyin/web/get_sec_user_id",
                "user",
                ("sec_user_id", "sec_uid", "secUid"),
            ),
            (
                "/api/v1/douyin/web/get_aweme_id",
                "video",
                ("aweme_id", "awemeId"),
            ),
        ):
            try:
                payload = self.client.request(
                    "GET", path, params={"url": url}, cost=self.share_link_cost_tokens
                )
            except ProviderError as exc:
                if exc.status in {401, 402, 403}:
                    raise
                continue
            except Exception:
                continue
            data = unwrap_data(payload)
            value = _find(data, keys)
            if value in (None, "", []):
                if isinstance(data, str) and data.strip():
                    value = data.strip()
            text_value = str(value or "").strip()
            if text_value and not text_value.startswith(("http://", "https://")):
                return {"kind": kind, "id": text_value, "url": url}
        for fallback_path, kind, keys in (
            ("/api/v1/douyin/web/get_all_sec_user_id", "user", ("sec_user_id", "sec_uid", "secUid")),
            ("/api/v1/douyin/web/get_all_aweme_id", "video", ("aweme_id", "awemeId")),
        ):
            try:
                payload = self.client.request(
                    "POST",
                    fallback_path,
                    json_body=[url],
                    cost=self.share_link_cost_tokens,
                )
            except ProviderError as exc:
                if exc.status in {401, 402, 403}:
                    raise
                continue
            except Exception:
                continue
            data = unwrap_data(payload)
            candidates: list[Any] = []
            if isinstance(data, list):
                candidates.extend(data[:3])
            elif isinstance(data, dict):
                candidates.extend(
                    value for value in data.values() if isinstance(value, (list, dict, str))
                )
            for candidate in candidates:
                value = _find(candidate, keys) if isinstance(candidate, dict) else candidate
                text_value = str(value or "").strip()
                if text_value and not text_value.startswith(("http://", "https://")):
                    return {"kind": kind, "id": text_value, "url": url}
        raise ValueError("无法解析抖音短链或分享文本中的主页/作品")

    def balance(self) -> BalanceResponse:
        payload = self.client.request("GET", self.provider.balance_path, cost=0)
        data = unwrap_data(payload)
        user_data = data.get("user_data") if isinstance(data, dict) else None
        if not isinstance(user_data, dict):
            user_data = data if isinstance(data, dict) else {}
        raw_balance = user_data.get("balance")
        free_credit = user_data.get("free_credit")
        if raw_balance is None:
            return BalanceResponse(None, "USD", None, "TikHub 余额接口未返回余额")
        usd = Decimal(str(raw_balance)) + Decimal(str(free_credit or 0))
        tokens = _usd_to_tokens(self.settings, usd)
        text = (
            f"剩余 ${usd.quantize(Decimal('0.0001'))}（约 {tokens} token）"
            if tokens is not None
            else f"剩余 ${usd.quantize(Decimal('0.0001'))}"
        )
        return BalanceResponse(usd, "USD", tokens, text)


class JustOneAPIProvider(JsonProvider):
    provider_id = "justoneapi"
    label = "JustOneAPI"
    adapter = "justoneapi"
    supports_user_search = True
    supports_share_link = True

    @property
    def search_page_size(self) -> int:
        return 10 if self.platform == "douyin" else 20

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        params: dict[str, Any] = {"keyword": keyword, "page": page}
        if self.platform == "douyin" and state.get("searchId"):
            params["searchId"] = state["searchId"]
        payload = self.client.request(
            "GET", self.search_path, params=params, cost=self.search_cost_tokens
        )
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"searchId": str(_find(payload, ("searchId", "search_id")) or "")},
            has_more=_has_more(payload),
        )

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        if self.platform == "douyin":
            path = self.user_search_path or "/api/douyin/search-user/v2"
        elif self.platform == "xhs":
            path = self.user_search_path or "/api/xiaohongshu/search-user/v2"
        else:
            raise ValueError("该平台不支持用户搜索")
        payload = self.client.request(
            "GET",
            path,
            params={"keyword": keyword, "page": page},
            cost=self.user_search_cost_tokens,
        )
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={},
            has_more=_has_more(payload),
        )

    def user(self, user_id: str, profile_url: str = "") -> Any:
        params = (
            {"secUid": user_id}
            if self.platform == "douyin"
            else {"userId": user_id or profile_url}
        )
        return self.client.request(
            "GET", self.user_path, params=params, cost=self.user_cost_tokens
        )

    def resolve_share_link(self, url: str) -> dict[str, Any]:
        path = (
            self.share_link_path
            if self.share_link_path_configured
            else (
                "/api/douyin/share-url-transfer/v1"
                if self.platform == "douyin"
                else "/api/xiaohongshu/share-url-transfer/v1"
                if self.platform == "xhs"
                else ""
            )
        )
        if not path:
            raise ValueError("该平台不支持短链解析")
        payload = self.client.request(
            "GET", path, params={"shareUrl": url}, cost=self.share_link_cost_tokens
        )
        data = unwrap_data(payload)
        redirect = ""
        if isinstance(data, dict):
            redirect = str(data.get("redirect_url") or data.get("redirectUrl") or "")
        if not redirect:
            raise ValueError("短链解析未返回跳转地址")
        parts = [unquote(part) for part in urlsplit(redirect).path.split("/") if part]
        kind = ""
        resource_id = ""
        for value_kind, marker in (
            ("user", "user"),
            ("user", "profile"),
            ("video", "video"),
            ("video", "explore"),
            ("video", "item"),
        ):
            if marker in parts:
                index = parts.index(marker)
                candidate = ""
                if marker == "user" and index + 2 < len(parts) and parts[index + 1] == "profile":
                    candidate = parts[index + 2]
                elif index + 1 < len(parts):
                    candidate = parts[index + 1]
                if candidate:
                    kind = value_kind
                    resource_id = candidate
                    break
        if not resource_id:
            raise ValueError("分享链接未包含可识别的用户或作品 ID")
        return {"kind": kind, "id": resource_id, "url": redirect}


class SocialDataXProvider(JsonProvider):
    provider_id = "socialdatax"
    label = "SocialDataX"
    adapter = "socialdatax"
    supports_balance = True
    supports_user_search = True
    search_page_size = 20

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        body: dict[str, Any] = {"keyword": keyword}
        if state.get("page_token"):
            body["page_token"] = state["page_token"]
        payload = self.client.request(
            "POST", self.search_path, json_body=body, cost=self.search_cost_tokens
        )
        token = _find(payload, ("page_token", "next_page_token"))
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"page_token": str(token)} if token else {},
            has_more=bool(token),
        )

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        state = state or {}
        body: dict[str, Any] = {"keyword": keyword}
        if state.get("page_token"):
            body["page_token"] = state["page_token"]
        payload = self.client.request(
            "POST",
            self.user_search_path
            or f"/socialdatax/api/v1/{self.platform}/user/search",
            json_body=body,
            cost=self.user_search_cost_tokens,
        )
        token = _find(payload, ("next_page_token", "page_token"))
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"page_token": str(token)} if token else {},
            has_more=bool(token),
        )

    def user(self, user_id: str, profile_url: str = "") -> Any:
        body: dict[str, Any]
        if profile_url:
            body = {"profile_url": profile_url}
        elif self.platform == "douyin":
            body = {"sec_user_id": user_id}
        else:
            body = {"user_id": user_id}
        return self.client.request(
            "POST", self.user_path, json_body=body, cost=self.user_cost_tokens
        )

    def balance(self) -> BalanceResponse:
        payload = self.client.request("GET", self.provider.balance_path, cost=0)
        data = unwrap_data(payload)
        balance = _find(data, ("balance", "points"))
        if balance is None:
            return BalanceResponse(None, "points", None, "SocialDataX 余额接口未返回余额")
        points = Decimal(str(balance))
        rate = self.provider.balance_token_rate or Decimal("10")
        tokens = int(points * rate)
        return BalanceResponse(points, "points", tokens, f"剩余 {points} 积分（约 {tokens} token）")


class RedFoxProvider(JsonProvider):
    provider_id = "redfox"
    label = "RedFoxHub"
    adapter = "redfox"
    supports_balance = True
    search_page_size = 20

    supports_user_search = True

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        offset = int(state.get("offset") or (page - 1) * 20)
        body = {"keyword": keyword, "offset": offset, "sortType": "_0"}
        payload = self.client.request(
            "POST", self.search_path, json_body=body, cost=self.search_cost_tokens
        )
        has_more = _has_more(payload)
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"offset": str(offset + 20)} if has_more else {},
            has_more=has_more,
        )

    def search_users(
        self, keyword: str, page: int = 1, state: dict[str, str] | None = None
    ) -> SearchResponse:
        state = state or {}
        offset = int(state.get("offset") or (page - 1) * 20)
        path = self.user_search_path or (
            "/story/api/dyData/searchUser"
            if self.platform == "douyin"
            else "/story/api/xhsUser/searchUser"
        )
        payload = self.client.request(
            "POST",
            path,
            json_body={"keyword": keyword, "offset": offset, "sortType": "_0"},
            cost=self.user_search_cost_tokens,
        )
        has_more = _has_more(payload)
        return SearchResponse(
            payload=payload,
            items=_items(payload),
            state={"offset": str(offset + 20)} if has_more else {},
            has_more=has_more,
        )

    def user(self, user_id: str, profile_url: str = "") -> Any:
        if self.platform == "douyin":
            body: dict[str, Any] = {"accountId": user_id}
            return self.client.request(
                "POST", self.user_path, json_body=body, cost=self.user_cost_tokens
            )
        body: dict[str, Any] = {}
        profile_id = ""
        if profile_url:
            parts = [part for part in urlsplit(profile_url).path.split("/") if part]
            if "profile" in parts:
                index = parts.index("profile")
                if index + 1 < len(parts):
                    profile_id = parts[index + 1]
        if profile_id:
            body["userId"] = profile_id
        if user_id:
            if len(user_id) == 24 and all(ch in "0123456789abcdefABCDEF" for ch in user_id):
                body.setdefault("userId", user_id)
            else:
                body["accountId"] = user_id
        if "accountId" not in body:
            body["accountId"] = body.get("userId") or user_id
        return self.client.request(
            "POST", self.user_path, json_body=body, cost=self.user_cost_tokens
        )

    def balance(self) -> BalanceResponse:
        payload = self.client.request(
            "GET",
            self.provider.balance_path,
            params={"apiKey": self.provider.api_key},
            cost=0,
        )
        data = unwrap_data(payload)
        points = _find(data, ("totalAvailablePoints", "total_available_points"))
        if points is None:
            return BalanceResponse(None, "points", None, "RedFoxHub 余额接口未返回积分")
        amount = Decimal(str(points))
        rate = self.provider.balance_token_rate or Decimal("100")
        tokens = int(amount * rate)
        return BalanceResponse(amount, "points", tokens, f"剩余 {amount.quantize(Decimal('0.01'))} 积分（约 {tokens} token）")


MULTI_PROVIDERS = {
    "everyinfra": EveryInfraProvider,
    "tikhub": TikHubProvider,
    "justoneapi": JustOneAPIProvider,
    "socialdatax": SocialDataXProvider,
    "redfox": RedFoxProvider,
}


def build_multi_provider(
    settings: Settings,
    option: PlatformProviderRuntime,
    platform: str,
) -> Provider | None:
    adapter = option.provider.adapter
    provider_class = MULTI_PROVIDERS.get(adapter)
    if provider_class is None:
        return None
    return provider_class(settings, option, platform)
