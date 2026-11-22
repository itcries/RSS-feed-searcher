from __future__ import annotations

import httpx
import pytest
import respx

from contentfetch.config import Secrets
from contentfetch.core.discovery import discover, filter_reason, generate_queries
from contentfetch.core.search import SearchError, make_adapter
from contentfetch.core.search.api_adapters import BraveAdapter, SerpApiAdapter, TavilyAdapter
from contentfetch.core.search.base import SearchParams
from contentfetch.core.search.searxng import SearxngAdapter
from contentfetch.core.urls import (
    clean_url,
    domain_matches,
    normalize_url,
    parse_domain_list,
)

# --- URL normalization ------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("https://www.Example.com/post/?utm_source=x&utm_medium=y", "http://example.com/post"),
        ("https://example.com/a?b=2&a=1#frag", "https://example.com/a?a=1&b=2"),
        ("https://example.com:443/x/index.html", "https://example.com/x/"),
        ("https://example.com/x?fbclid=123&gclid=9", "https://example.com/x"),
        ("https://example.com/%D0%BA%D0%B0%D0%B2%D0%B0", "https://example.com/кава"),
    ],
)
def test_normalize_equivalent(a: str, b: str) -> None:
    assert normalize_url(a) == normalize_url(b)


def test_normalize_keeps_meaningful_params() -> None:
    assert normalize_url("https://e.com/p?id=1") != normalize_url("https://e.com/p?id=2")


def test_clean_url_strips_tracking_keeps_www() -> None:
    assert clean_url("https://www.e.com/a?utm_campaign=z&q=1#top") == "https://www.e.com/a?q=1"
    assert clean_url("HTTPS://E.COM") == "https://e.com/"


def test_domain_helpers() -> None:
    assert domain_matches("https://blog.example.com/x", ["example.com"])
    assert not domain_matches("https://notexample.com/x", ["example.com"])
    assert parse_domain_list("example.com, https://www.foo.org/path\nbar.net") == [
        "example.com",
        "foo.org",
        "bar.net",
    ]


# --- Query generation ---------------------------------------------------------


def test_generate_queries_basic() -> None:
    q = generate_queries("cold brew", ["recipe"], ["{kw}", "{kw} guide", "how to {kw}"], None, 10)
    assert q == ["cold brew", "cold brew recipe", "cold brew guide", "how to cold brew"]


def test_generate_queries_dedupes_and_caps() -> None:
    q = generate_queries("Кава", [], ["{kw}", "що таке {kw}", "{kw} поради"], None, 2)
    assert q == ["Кава", "що таке Кава"]


def test_generate_queries_skips_question_prefix_for_question_keywords() -> None:
    q = generate_queries(
        "як заварити каву", [], ["{kw}", "як {kw}", "що таке {kw}", "{kw} поради"], None, 10
    )
    assert q == ["як заварити каву", "як заварити каву поради"]
    q = generate_queries("how to brew", [], ["{kw}", "how to {kw}", "{kw} guide"], None, 10)
    assert q == ["how to brew", "how to brew guide"]


def test_generate_queries_site_filter() -> None:
    q = generate_queries("x", [], ["{kw}", "{kw} guide"], ["a.com", "b.org"], 4)
    assert q == ["x site:a.com", "x guide site:a.com", "x site:b.org", "x guide site:b.org"]


def test_filter_reason() -> None:
    assert filter_reason("https://e.com/a.pdf", [], [], False) is not None
    assert filter_reason("https://e.com/a.pdf", [], [], True) is None
    assert filter_reason("https://e.com/img.JPG", [], [], True) == "non-HTML file (.jpg)"
    assert filter_reason("https://bad.com/x", [], ["bad.com"], False) == "blocked domain"
    assert (
        filter_reason("https://e.com/x", ["good.com"], [], False) == "outside include-only domains"
    )
    assert filter_reason("ftp://e.com/x", [], [], False) is not None
    assert "video/social" in (
        filter_reason("https://www.youtube.com/watch?v=1", [], [], False, ["youtube.com"]) or ""
    )
    assert filter_reason("https://e.com/article", [], [], False) is None


# --- Adapters (mocked network) -----------------------------------------------------


def _searx_payload(urls: list[str]) -> dict:
    return {
        "results": [{"url": u, "title": f"T {u}", "content": "s", "engines": ["x"]} for u in urls]
    }


@respx.mock
async def test_searxng_adapter_params_and_parse() -> None:
    route = respx.get("http://localhost:8888/search").mock(
        return_value=httpx.Response(
            200, json=_searx_payload(["https://a.com/1", "https://b.com/2"])
        )
    )
    async with httpx.AsyncClient() as client:
        res = await SearxngAdapter("http://localhost:8888").search(
            client, SearchParams("coffee", "uk", "UA", "month", 2, 10)
        )
    params = route.calls.last.request.url.params
    assert params["format"] == "json" and params["language"] == "uk-UA"
    assert params["time_range"] == "month" and params["pageno"] == "2"
    assert [r.position for r in res] == [11, 12]


@respx.mock
async def test_searxng_unreachable_message() -> None:
    respx.get("http://localhost:8888/search").mock(side_effect=httpx.ConnectError("refused"))
    async with httpx.AsyncClient() as client:
        with pytest.raises(SearchError, match="Docker"):
            await SearxngAdapter("http://localhost:8888").search(client, SearchParams("x"))


@respx.mock
async def test_api_adapters_parse_and_hide_keys() -> None:
    respx.get("https://api.search.brave.com/res/v1/web/search").mock(
        return_value=httpx.Response(
            200, json={"web": {"results": [{"url": "https://a.com", "title": "A"}]}}
        )
    )
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json={"results": [{"url": "https://t.com", "title": "T"}]})
    )
    respx.get("https://serpapi.com/search.json").mock(return_value=httpx.Response(401))
    async with httpx.AsyncClient() as client:
        p = SearchParams("q", date_filter="week")
        assert (await BraveAdapter("k1").search(client, p))[0].url == "https://a.com"
        assert (await TavilyAdapter("k2").search(client, p))[0].url == "https://t.com"
        with pytest.raises(SearchError) as ei:
            await SerpApiAdapter("SECRET-KEY").search(client, p)
        assert "SECRET-KEY" not in str(ei.value)


def test_make_adapter_requires_key() -> None:
    from contentfetch.config import AppConfig

    with pytest.raises(SearchError, match="API key"):
        make_adapter("brave", AppConfig(), Secrets(brave_api_key=None))


# --- Discovery ------------------------------------------------------------------


@respx.mock
async def test_discover_dedupes_filters_and_interleaves() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params["q"]
        if q == "a":
            urls = ["https://x.com/1?utm_source=z", "https://y.com/2", "https://bad.com/3"]
        else:
            urls = ["https://www.x.com/1", "https://z.com/file.zip", "https://w.com/4"]
        return httpx.Response(200, json=_searx_payload(urls))

    respx.get("http://localhost:8888/search").mock(side_effect=handler)
    async with httpx.AsyncClient() as client:
        out = await discover(
            SearxngAdapter("http://localhost:8888"),
            client,
            ["a", "b"],
            language="en",
            region="",
            date_filter="any",
            results_per_query=3,
            max_pages=1,
            limit=10,
            include_domains=[],
            blocked_domains=["bad.com"],
        )
    urls = [c.url for c in out.candidates]
    assert urls == ["https://x.com/1", "https://y.com/2", "https://w.com/4"]
    assert out.duplicate_count == 1
    assert {r for _, r in out.skipped} == {"blocked domain", "non-HTML file (.zip)"}


@respx.mock
async def test_discover_partial_failure_continues_total_failure_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["q"] == "bad":
            return httpx.Response(500)
        return httpx.Response(200, json=_searx_payload(["https://ok.com/1"]))

    respx.get("http://localhost:8888/search").mock(side_effect=handler)
    kw = dict(
        language="en", region="", date_filter="any", results_per_query=5, max_pages=2,
        limit=5, include_domains=[], blocked_domains=[],
    )  # fmt: skip
    adapter = SearxngAdapter("http://localhost:8888")
    async with httpx.AsyncClient() as client:
        out = await discover(adapter, client, ["good", "bad"], **kw)  # type: ignore[arg-type]
        assert len(out.candidates) == 1 and len(out.errors) == 1
        with pytest.raises(SearchError):
            await discover(adapter, client, ["bad"], **kw)  # type: ignore[arg-type]


@respx.mock
async def test_searxng_rate_limited_engines_raise() -> None:
    respx.get("http://localhost:8888/search").mock(
        return_value=httpx.Response(
            200, json={"results": [], "unresponsive_engines": [["google", "too many requests"]]}
        )
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(SearchError, match="google: too many requests"):
            await SearxngAdapter("http://localhost:8888").search(client, SearchParams("x"))
