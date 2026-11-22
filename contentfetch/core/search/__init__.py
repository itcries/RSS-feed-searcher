"""Search providers and the factory that picks one."""

from __future__ import annotations

from collections.abc import Callable

from contentfetch.config import AppConfig, Secrets
from contentfetch.core.search.api_adapters import BraveAdapter, SerpApiAdapter, TavilyAdapter
from contentfetch.core.search.base import SearchAdapter, SearchError, SearchParams, SearchResult
from contentfetch.core.search.searxng import SearxngAdapter

__all__ = [
    "SearchAdapter",
    "SearchError",
    "SearchParams",
    "SearchResult",
    "available_providers",
    "make_adapter",
]

_API: dict[str, Callable[[str], SearchAdapter]] = {
    "brave": BraveAdapter,
    "tavily": TavilyAdapter,
    "serpapi": SerpApiAdapter,
}


def available_providers(secrets: Secrets) -> list[str]:
    """SearXNG is always available; API providers only when their key is set."""
    return ["searxng", *[p for p in _API if secrets.get(p)]]


def make_adapter(provider: str, cfg: AppConfig, secrets: Secrets) -> SearchAdapter:
    """Build the adapter for ``provider``; raises ``SearchError`` if its key is missing."""
    if provider == "searxng":
        return SearxngAdapter(cfg.search.searxng_url)
    if provider not in _API:
        raise SearchError(f"Unknown search provider: {provider}")
    key = secrets.get(provider)
    if not key:
        raise SearchError(f"{provider} needs an API key in .env ({provider.upper()}_API_KEY).")
    return _API[provider](key)
