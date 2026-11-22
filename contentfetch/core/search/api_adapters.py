"""Optional paid/free-tier API adapters: Brave, Tavily, SerpAPI (enabled only with a key)."""

from __future__ import annotations

from typing import ClassVar

import httpx

from contentfetch.core.search.base import (
    SearchAdapter,
    SearchError,
    SearchParams,
    SearchResult,
    offset_position,
)


def _check(r: httpx.Response, provider: str) -> None:
    if r.status_code in (401, 403):
        raise SearchError(f"{provider}: API key rejected (HTTP {r.status_code}). Check .env.")
    if r.status_code == 429:
        raise SearchError(f"{provider}: rate limit or quota exceeded (HTTP 429).")
    if r.status_code >= 400:
        raise SearchError(f"{provider}: HTTP {r.status_code}")


async def _request(client: httpx.AsyncClient, provider: str, **kwargs: object) -> httpx.Response:
    try:
        return await client.request(timeout=30, **kwargs)  # type: ignore[arg-type]
    except httpx.HTTPError as e:
        # str(e) can include the request URL (with the key for SerpAPI); don't use it.
        raise SearchError(f"{provider}: network error ({type(e).__name__})") from e


class BraveAdapter(SearchAdapter):
    name = "brave"
    _FRESH: ClassVar[dict[str, str]] = {"week": "pw", "month": "pm", "year": "py"}

    def __init__(self, api_key: str) -> None:
        self._key = api_key

    async def search(self, client: httpx.AsyncClient, params: SearchParams) -> list[SearchResult]:
        count = min(params.count, 20)
        q: dict[str, str | int] = {
            "q": params.query,
            "count": count,
            "offset": params.page - 1,
            "search_lang": params.language,
        }
        if params.region:
            q["country"] = params.region.upper()
        if params.date_filter in self._FRESH:
            q["freshness"] = self._FRESH[params.date_filter]
        r = await _request(
            client,
            "Brave",
            method="GET",
            url="https://api.search.brave.com/res/v1/web/search",
            params=q,
            headers={"X-Subscription-Token": self._key, "Accept": "application/json"},
        )
        _check(r, "Brave")
        items = (r.json().get("web") or {}).get("results") or []
        p = SearchParams(**{**params.__dict__, "count": count})
        return [
            SearchResult(
                url=it["url"],
                title=it.get("title", ""),
                snippet=it.get("description", ""),
                query=params.query,
                position=offset_position(p, i),
                engine="brave",
            )
            for i, it in enumerate(items)
            if it.get("url")
        ]


class TavilyAdapter(SearchAdapter):
    name = "tavily"
    supports_paging = False

    def __init__(self, api_key: str) -> None:
        self._key = api_key

    async def search(self, client: httpx.AsyncClient, params: SearchParams) -> list[SearchResult]:
        body: dict[str, object] = {"query": params.query, "max_results": min(params.count, 20)}
        if params.date_filter in ("week", "month", "year"):
            body["time_range"] = params.date_filter
        r = await _request(
            client,
            "Tavily",
            method="POST",
            url="https://api.tavily.com/search",
            json=body,
            headers={"Authorization": f"Bearer {self._key}"},
        )
        _check(r, "Tavily")
        items = r.json().get("results") or []
        return [
            SearchResult(
                url=it["url"],
                title=it.get("title", ""),
                snippet=it.get("content", ""),
                query=params.query,
                position=i + 1,
                engine="tavily",
            )
            for i, it in enumerate(items)
            if it.get("url")
        ]


class SerpApiAdapter(SearchAdapter):
    name = "serpapi"
    _TBS: ClassVar[dict[str, str]] = {"week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}

    def __init__(self, api_key: str) -> None:
        self._key = api_key

    async def search(self, client: httpx.AsyncClient, params: SearchParams) -> list[SearchResult]:
        q: dict[str, str | int] = {
            "engine": "google",
            "q": params.query,
            "hl": params.language,
            "num": params.count,
            "start": (params.page - 1) * params.count,
            "api_key": self._key,
        }
        if params.region:
            q["gl"] = params.region.lower()
        if params.date_filter in self._TBS:
            q["tbs"] = self._TBS[params.date_filter]
        r = await _request(
            client, "SerpAPI", method="GET", url="https://serpapi.com/search.json", params=q
        )
        _check(r, "SerpAPI")
        items = r.json().get("organic_results") or []
        return [
            SearchResult(
                url=it["link"],
                title=it.get("title", ""),
                snippet=it.get("snippet", ""),
                query=params.query,
                position=offset_position(params, i),
                engine="serpapi",
            )
            for i, it in enumerate(items)
            if it.get("link")
        ]
