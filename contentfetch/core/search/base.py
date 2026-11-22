"""Search adapter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx


class SearchError(Exception):
    """A provider failed. Messages must never contain API keys."""


@dataclass(frozen=True)
class SearchParams:
    query: str
    language: str = "en"
    region: str = ""  # ISO country code, e.g. "US", "UA"
    date_filter: str = "any"  # any | year | month | week
    page: int = 1  # 1-based
    count: int = 20


@dataclass(frozen=True)
class SearchResult:
    url: str
    title: str
    snippet: str
    query: str
    position: int  # 1-based position across pages for this query
    engine: str = ""


class SearchAdapter(ABC):
    """One search provider. ``supports_paging`` = False means only page 1 is requested."""

    name: str = "base"
    supports_paging: bool = True

    @abstractmethod
    async def search(self, client: httpx.AsyncClient, params: SearchParams) -> list[SearchResult]:
        """Run one query for one result page."""


def offset_position(params: SearchParams, index: int) -> int:
    """Absolute 1-based position of the ``index``-th (0-based) result on ``params.page``."""
    return (params.page - 1) * params.count + index + 1
