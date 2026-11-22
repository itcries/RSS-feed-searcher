from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx
from sqlmodel import Session, select

from contentfetch.config import AppConfig, FetchConfig
from contentfetch.core.extract.checks import (
    challenge_reason,
    date_reason,
    has_paywall_marker,
    language_reason,
    listing_reason,
)
from contentfetch.core.extract.dedupe import find_near_duplicates, hamming, simhash
from contentfetch.core.extract.extractor import detect_language, extract_article
from contentfetch.core.fetch.cache import PageCacheStore
from contentfetch.core.fetch.fetcher import Fetcher
from contentfetch.core.pipeline import create_search, fetch_stage
from contentfetch.core.urls import normalize_url
from contentfetch.db.models import Article, Candidate, CandidateStatus
from tests.conftest import fixture_html

FAST = FetchConfig(per_domain_delay_seconds=0, backoff_seconds=0, retries=2)

# --- extraction on fixtures ---------------------------------------------------------


def test_extract_english_article_clean_and_complete() -> None:
    ex = extract_article(
        fixture_html("article_en.html"), "https://example-coffee.test/cold-brew-guide"
    )
    assert ex is not None
    assert ex.title == "How to Make Cold Brew Coffee at Home: A Complete Guide"
    assert ex.author == "Jane Doe"
    assert ex.published == date(2026, 3, 3) and ex.updated == date(2026, 10, 10)
    assert ex.site_name == "Example Coffee Blog"
    assert ex.language == "en"
    assert ex.canonical_url == "https://example-coffee.test/cold-brew-guide"
    assert ex.image_url and ex.image_url.endswith("hero.jpg")
    for junk in ("cookies", "ADVERTISEMENT", "Popular posts", "Great post", "rights reserved"):
        assert junk not in ex.text, junk
    assert {"level": 2, "text": "Grind size"} in ex.headings
    assert "## Steeping time" in ex.markdown
    assert "| 1:8 |" in ex.markdown  # tables preserved
    assert ex.links == [
        {
            "text": "extraction primer",
            "url": "https://coffee-science.test/extraction",
            "type": "external",
        }
    ]
    assert ex.word_count > 350


def test_extract_ukrainian_article() -> None:
    ex = extract_article(
        fixture_html("article_uk.html"), "https://kava-blog.test/yak-pryhotuvaty-kavu"
    )
    assert ex is not None
    assert ex.title.startswith("Як приготувати смачну каву")
    assert ex.author == "Олена Коваленко"
    assert ex.language == "uk"
    assert ex.published == date(2026, 9, 12)


def test_language_detection_uk_vs_ru() -> None:
    assert detect_language(fixture_html("article_ru.html"))[0] == "ru"
    ex = extract_article(fixture_html("article_ru.html"), "https://ru.test/kofe")
    assert ex is not None and ex.language == "ru"
    assert language_reason(ex.language, "uk") == "wrong language (ru, expected uk)"
    assert language_reason("uk", "uk") is None


def test_listing_challenge_paywall_detection() -> None:
    ex = extract_article(fixture_html("listing.html"), "https://example-coffee.test/blog")
    assert ex is not None
    html = fixture_html("listing.html")
    assert listing_reason(
        "https://example-coffee.test/blog", ex.markdown, ex.word_count, html, ex.text
    )
    art_html = fixture_html("article_en.html")
    art = extract_article(art_html, "https://e.test/2026/cold-brew")
    assert art is not None
    assert (
        listing_reason(
            "https://e.test/2026/cold-brew", art.markdown, art.word_count, art_html, art.text
        )
        is None
    )
    assert listing_reason("https://e.test/category/coffee/", "", 500)
    assert listing_reason("https://e.test/", "", 500) == "homepage, not a single article"
    assert listing_reason("https://e.test/2026/cold-brew-guide", "plain text", 500) is None
    assert challenge_reason(fixture_html("challenge.html"))
    assert challenge_reason(fixture_html("article_en.html")) is None
    assert has_paywall_marker(fixture_html("paywall.html"))
    assert not has_paywall_marker(fixture_html("article_en.html"))


def test_date_reason() -> None:
    today = date(2026, 11, 22)
    assert date_reason(date(2026, 1, 1), None, "month", today)
    assert date_reason(date(2026, 1, 1), date(2026, 11, 20), "month", today) is None
    assert date_reason(None, None, "week", today) is None
    assert date_reason(date(2020, 1, 1), None, "any", today) is None


def test_simhash_near_duplicates() -> None:
    a = extract_article(fixture_html("article_en.html"), "https://a.test/x")
    b = extract_article(fixture_html("article_en_dup.html"), "https://b.test/y")
    c = extract_article(fixture_html("article_uk.html"), "https://c.test/z")
    assert a and b and c
    ha, hb, hc = simhash(a.text), simhash(b.text), simhash(c.text)
    assert hamming(ha, hb) <= 10 < hamming(ha, hc)
    dupes = find_near_duplicates([(1, ha, 400), (2, hb, 420), (3, hc, 200)], 10)
    assert dupes == {1: 2}  # the longer one (2) is kept


# --- fetcher ---------------------------------------------------------------------------


@respx.mock
async def test_fetcher_robots_status_types_retries() -> None:
    respx.get("https://s.test/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
    )
    respx.get("https://s.test/ok").mock(
        return_value=httpx.Response(200, html="<p>hi</p>", headers={"content-type": "text/html"})
    )
    respx.get("https://s.test/denied").mock(return_value=httpx.Response(403))
    respx.get("https://s.test/img").mock(
        return_value=httpx.Response(200, content=b"x", headers={"content-type": "image/png"})
    )
    flaky = respx.get("https://s.test/flaky").mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(429, headers={"retry-after": "0"}),
            httpx.Response(200, html="<p>ok</p>"),
        ]
    )
    respx.get("https://down.test/robots.txt").mock(return_value=httpx.Response(500))
    respx.get("https://nobots.test/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://nobots.test/a").mock(return_value=httpx.Response(200, html="<p>a</p>"))

    async with Fetcher(FAST) as f:
        assert (await f.fetch("https://s.test/ok")).ok
        assert (await f.fetch("https://s.test/private/x")).skip_reason == "disallowed by robots.txt"
        denied = await f.fetch("https://s.test/denied")
        assert (
            denied.skip_reason
            and "403" in denied.skip_reason
            and "not bypassed" in denied.skip_reason
        )
        assert (await f.fetch("https://s.test/img")).skip_reason == "non-HTML content (image/png)"
        assert (await f.fetch("https://s.test/flaky")).ok and flaky.call_count == 3
        assert "robots.txt returned HTTP 500" in (
            (await f.fetch("https://down.test/a")).skip_reason or ""
        )
        assert (await f.fetch("https://nobots.test/a")).ok


@respx.mock
async def test_fetcher_size_limit_and_cache(engine) -> None:
    respx.get("https://c.test/robots.txt").mock(return_value=httpx.Response(404))
    page = respx.get("https://c.test/page").mock(
        return_value=httpx.Response(200, html="<p>cached</p>")
    )
    respx.get("https://c.test/huge").mock(return_value=httpx.Response(200, html="x" * 20_000))
    cfg = FetchConfig(per_domain_delay_seconds=0, max_page_bytes=10_000)
    cache = PageCacheStore(engine, 7)
    async with Fetcher(cfg, cache) as f:
        assert (await f.fetch("https://c.test/huge")).skip_reason == "page too large"
        first = await f.fetch("https://c.test/page?utm_source=x")
        second = await f.fetch("https://c.test/page")
    assert first.ok and not first.from_cache
    assert second.from_cache and second.body == b"<p>cached</p>" and page.call_count == 1


# --- fetch stage end to end (mocked) ---------------------------------------------------------

PAGES = {
    "https://example-coffee.test/cold-brew-guide": "article_en.html",
    "https://syndicated.test/cold-brew": "article_en_dup.html",
    "https://example-coffee.test/category/coffee/": "listing.html",
    "https://example-coffee.test/tip": "short.html",
    "https://cf.test/protected": "challenge.html",
    "https://news.test/econ": "paywall.html",
    "https://ru.test/kofe": "article_ru.html",
}


@respx.mock
async def test_fetch_stage_records_every_outcome(engine, cfg: AppConfig) -> None:
    for host in {u.split("/")[2] for u in PAGES} | {"gone.test"}:
        respx.get(f"https://{host}/robots.txt").mock(return_value=httpx.Response(404))
    for url, fx in PAGES.items():
        respx.get(url).mock(return_value=httpx.Response(200, html=fixture_html(fx)))
    respx.get("https://gone.test/x").mock(return_value=httpx.Response(404))

    search = create_search(engine, primary_keyword="cold brew", language="en", min_words=150)
    assert search.id is not None
    with Session(engine) as s:
        for i, url in enumerate([*PAGES, "https://gone.test/x"]):
            s.add(
                Candidate(
                    search_id=search.id, url=url, normalized_url=normalize_url(url), position=i
                )
            )
        s.commit()

    await fetch_stage(engine, search.id, cfg)

    with Session(engine) as s:
        cands = {c.url: c for c in s.exec(select(Candidate))}
        arts = s.exec(select(Article)).all()
    reasons = {u: c.skip_reason for u, c in cands.items()}
    assert all(c.status != CandidateStatus.NEW for c in cands.values())
    assert all(c.skip_reason for c in cands.values() if c.status == CandidateStatus.SKIPPED)
    assert "listing" in (reasons["https://example-coffee.test/category/coffee/"] or "")
    assert "too short" in (reasons["https://example-coffee.test/tip"] or "")
    assert "CAPTCHA" in (reasons["https://cf.test/protected"] or "")
    assert "paywalled" in (reasons["https://news.test/econ"] or "")
    assert "wrong language (ru" in (reasons["https://ru.test/kofe"] or "")
    assert "not found (HTTP 404)" in (reasons["https://gone.test/x"] or "")
    # The two cold-brew pages are near-duplicates: one kept, one skipped at dedupe.
    kept = [a for a in arts if a.duplicate_of is None]
    assert len(arts) == 2 and len(kept) == 1
    dup_cand = [c for c in cands.values() if c.skip_stage == "dedupe"]
    assert len(dup_cand) == 1 and "near-duplicate" in (dup_cand[0].skip_reason or "")


@pytest.mark.parametrize("stop_after", [0])
@respx.mock
async def test_fetch_stage_pause_leaves_work_for_resume(
    engine, cfg: AppConfig, stop_after: int
) -> None:
    from contentfetch.core.pipeline import StopRequested

    search = create_search(engine, primary_keyword="x")
    assert search.id is not None
    with Session(engine) as s:
        s.add(Candidate(search_id=search.id, url="https://p.test/a", normalized_url="p.test/a"))
        s.commit()
    with pytest.raises(StopRequested):
        await fetch_stage(engine, search.id, cfg, should_stop=lambda: True)
    with Session(engine) as s:
        assert s.exec(select(Candidate)).one().status == CandidateStatus.NEW


def test_clean_title_strips_site_suffix() -> None:
    from contentfetch.core.extract.extractor import clean_title

    assert (
        clean_title(
            "The Ultimate Sourdough Starter Guide | The Perfect Loaf",
            "The Perfect Loaf",
            "theperfectloaf.com",
        )
        == "The Ultimate Sourdough Starter Guide"
    )
    assert (
        clean_title(
            "How to Make a Starter (and Keep It Alive) — Hauste | Everything Entertaining for the Modern Host",
            "Hauste | Everything Entertaining for the Modern Host",
            "hauste.co",
        )
        == "How to Make a Starter (and Keep It Alive)"
    )
    assert clean_title("Як заварити каву - Gemini", None, "gemini.ua") == "Як заварити каву"
    assert (
        clean_title("Cold brew - a guide - part 2", "Other", "x.test")
        == "Cold brew - a guide - part 2"
    )
    assert clean_title("Coffee | X", "X", "x.com") == "Coffee | X"  # too short to strip


@respx.mock
async def test_robots_exact_agent_matching() -> None:
    respx.get("https://w.test/robots.txt").mock(
        return_value=httpx.Response(
            200, text="User-agent: Fetch\nDisallow: /\n\nUser-agent: *\nDisallow: /w/\n"
        )
    )
    respx.get("https://w.test/wiki/A").mock(return_value=httpx.Response(200, html="<p>a</p>"))
    async with Fetcher(FAST) as f:
        assert (await f.fetch("https://w.test/wiki/A")).ok
        assert (
            await f.fetch("https://w.test/w/index.php")
        ).skip_reason == "disallowed by robots.txt"


def test_clean_author() -> None:
    from contentfetch.core.extract.extractor import clean_author

    assert (
        clean_author("Микола Бондар Експерт із якості кави та чаю Розробка рецептів")
        == "Микола Бондар"
    )
    assert clean_author("Jane Doe") == "Jane Doe"
    assert (
        clean_author("Jane Doe, John Smith, Ann Lee, Bob Ray")
        == "Jane Doe, John Smith, Ann Lee, Bob Ray"
    )
    assert clean_author("  ") is None
    assert clean_author("Sam Lee Senior Editor at Coffee Weekly") == "Sam Lee"
    assert clean_author("Staff") == "Staff"
