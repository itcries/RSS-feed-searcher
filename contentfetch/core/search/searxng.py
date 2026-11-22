"""SearXNG adapter (self-hosted, JSON API)."""

from __future__ import annotations

import httpx

from contentfetch.core.search.base import (
    SearchAdapter,
    SearchError,
    SearchParams,
    SearchResult,
    offset_position,
)

_TIME_RANGE = {"week": "week", "month": "month", "year": "year"}


class SearxngAdapter(SearchAdapter):
    name = "searxng"

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    async def search(self, client: httpx.AsyncClient, params: SearchParams) -> list[SearchResult]:
        lang = params.language
        if params.region:
            lang = f"{params.language}-{params.region.upper()}"
        q: dict[str, str | int] = {
            "q": params.query,
            "format": "json",
            "pageno": params.page,
            "language": lang,
            "safesearch": 0,
        }
        if params.date_filter in _TIME_RANGE:
            q["time_range"] = _TIME_RANGE[params.date_filter]
        try:
            r = await client.get(f"{self.base_url}/search", params=q, timeout=30)
        except httpx.HTTPError as e:
            raise SearchError(
                f"SearXNG is not reachable at {self.base_url} ({type(e).__name__}). "
                "Is Docker running? Try: docker compose up -d"
            ) from e
        if r.status_code == 403:
            raise SearchError("SearXNG refused JSON output. Enable 'json' in searxng/settings.yml.")
        if r.status_code != 200:
            raise SearchError(f"SearXNG returned HTTP {r.status_code}")
        data = r.json()
        down = [f"{e[0]}: {e[1]}" for e in data.get("unresponsive_engines") or [] if len(e) >= 2]
        if not data.get("results") and down:
            # Empty because the upstream engines refused, not because nothing exists.
            raise SearchError(
                "search engines unavailable (" + "; ".join(down[:3]) + "). "
                "They usually recover in a few minutes; then press Retry."
            )
        out: list[SearchResult] = []
        for i, item in enumerate(data.get("results", [])[: params.count]):
            url = item.get("url")
            if not url:
                continue
            out.append(
                SearchResult(
                    url=url,
                    title=item.get("title") or "",
                    snippet=item.get("content") or "",
                    query=params.query,
                    position=offset_position(params, i),
                    engine=",".join(item.get("engines") or []) or item.get("engine", ""),
                )
            )
        return out
