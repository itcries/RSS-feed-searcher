"""Ukrainian/Russian focus: queries per language, Ukrainian-site filters, dates, translations."""

from __future__ import annotations

import sqlite3
from datetime import date

import httpx
import respx
from sqlmodel import Session, select

from contentfetch.config import AppConfig, RankConfig, load_config
from contentfetch.core.discovery import discover, filter_reason, is_ukrainian_site, plan_queries
from contentfetch.core.extract.checks import challenge_reason, has_paywall_marker, language_reason
from contentfetch.core.extract.dates import find_text_date, parse_text_date
from contentfetch.core.pipeline import create_search, fetch_stage
from contentfetch.core.rank.scoring import Doc, score_documents
from contentfetch.core.rank.text import query_terms, stem
from contentfetch.core.search.searxng import SearxngAdapter
from contentfetch.core.urls import normalize_url
from contentfetch.db.models import Article, Candidate, CandidateStatus, Search
from contentfetch.db.session import dispose_engine, get_engine
from tests.conftest import fixture_html

CFG = load_config()
TEMPLATES = CFG.query_templates
UA_SITES = CFG.search.ukrainian_domains
SECTIONS = CFG.search.language_sections


def test_defaults_are_ukrainian() -> None:
    assert CFG.defaults.language == "uk" and CFG.defaults.languages == ["uk", "ru"]
    assert CFG.defaults.region == "UA" and CFG.defaults.ukrainian_sites_only
    assert CFG.save.transliterate_filenames is False
    assert "ru" in CFG.search.blocked_tlds and "ru" in CFG.languages


# --- queries -----------------------------------------------------------------------------


def test_plan_queries_uk_and_ru_variant_interleaved() -> None:
    plan = plan_queries(
        "заварити каву", [], ["uk", "ru"], {"ru": "заварить кофе"}, TEMPLATES, None, 3
    )
    assert plan[:4] == [
        ("заварити каву", "uk"), ("заварить кофе в Украине", "ru"),
        ("заварити каву що робити", "uk"), ("заварить кофе что делать Украина", "ru"),
    ]  # fmt: skip
    assert all(lang in ("uk", "ru") for _, lang in plan)


def test_plan_queries_without_variant_sends_only_bare_keyword_in_ru() -> None:
    plan = plan_queries("кава", ["помел"], ["uk", "ru"], {}, TEMPLATES, None, 3)
    ru = [q for q, lang in plan if lang == "ru"]
    assert ru == ["кава"]  # no "как кава" mixes
    assert ("кава помел", "uk") in plan


def test_question_keyword_in_russian_skips_question_templates() -> None:
    plan = plan_queries("как заварить кофе", [], ["ru"], {}, TEMPLATES, None, 10)
    assert all(not q.startswith(("как как", "что такое как")) for q, _ in plan)


@respx.mock
async def test_discovery_sends_each_query_in_its_language() -> None:
    route = respx.get("http://localhost:8888/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    async with httpx.AsyncClient() as client:
        out = await discover(
            SearxngAdapter("http://localhost:8888"), client, [("кава", "uk"), ("кофе", "ru")],
            language="uk", region="UA", date_filter="any", results_per_query=10, max_pages=1,
            limit=10, include_domains=[], blocked_domains=[],
        )  # fmt: skip
    langs = [c.request.url.params["language"] for c in route.calls]
    assert langs == ["uk-UA", "ru-UA"]
    assert out.queries == ["кава", "кофе [ru]"]


# --- Ukrainian-site filters ----------------------------------------------------------------


def test_ukrainian_site_detection_and_filters() -> None:
    assert is_ukrainian_site("https://kava.com.ua/a", [])
    assert is_ukrainian_site("https://www.liga.net/news/1", UA_SITES)
    assert not is_ukrainian_site("https://kava.com/a", UA_SITES)
    kw = dict(blocked_tlds=["ru", "su"], ukrainian_only=True, ukrainian_domains=UA_SITES,
              accepted_languages=["uk", "ru"], language_sections=SECTIONS)  # fmt: skip
    assert (
        filter_reason("https://news.ru/a", [], [], False, **kw) == "blocked top-level domain (.ru)"
    )  # type: ignore[arg-type]
    assert "not a Ukrainian site" in (filter_reason("https://kava.pl/a", [], [], False, **kw) or "")  # type: ignore[arg-type]
    # Generic zones (.com, .pro…) are checked on the page itself after downloading.
    assert filter_reason("https://jurconsult.pro/vlk/74", [], [], False, **kw) is None  # type: ignore[arg-type]
    assert filter_reason("https://site.ua/ru/a", [], [], False, **kw) is None  # type: ignore[arg-type]
    # Include-only domains override "Ukrainian sites only".
    assert filter_reason("https://kava.com/a", ["kava.com"], [], False, **kw) is None  # type: ignore[arg-type]
    only_uk = {**kw, "accepted_languages": ["uk"]}
    assert "ru language section" in (
        filter_reason("https://site.ua/ru/a", [], [], False, **only_uk) or ""
    )  # type: ignore[arg-type]
    assert filter_reason("https://site.ua/rubrika-kava", [], [], False, **only_uk) is None  # type: ignore[arg-type]


# --- language / markers / dates ----------------------------------------------------------------


def test_language_reason_accepts_several() -> None:
    assert language_reason("ru", ["uk", "ru"]) is None
    assert language_reason("en", ["uk", "ru"]) == "wrong language (en, expected uk or ru)"


def test_uk_ru_challenge_and_paywall_markers() -> None:
    assert challenge_reason("<html><title>Перевірка браузера…</title></html>")
    assert challenge_reason("<html><title>Доступ запрещён</title></html>")
    assert has_paywall_marker("<p>Щоб читати далі, оформіть передплату</p>")
    assert has_paywall_marker("<div>Доступно только для подписчиков</div>")


def test_parse_text_dates_uk_ru() -> None:
    today = date(2026, 11, 22)
    assert parse_text_date("Опубліковано 12 вересня 2026 р.", today) == date(2026, 9, 12)
    assert parse_text_date("3 марта 2025 г., 14:20", today) == date(2025, 3, 3)
    assert parse_text_date("Оновлено: 07.10.2026", today) == date(2026, 10, 7)
    assert parse_text_date("1 січ. 2024", today) == date(2024, 1, 1)
    assert parse_text_date("31 лютого 2026", today) is None  # invalid day
    assert parse_text_date("12 грудня 2030", today) is None  # future
    assert find_text_date(fixture_html("textdate_uk.html"), "", today) == date(2026, 3, 5)


# --- ranking ----------------------------------------------------------------------------------


def test_russian_stemming() -> None:
    assert stem("статьи") == stem("статья")
    assert stem("советы") == stem("совет")
    assert stem("кофе") == stem("кофе")
    assert query_terms(["как заварить кофе"]) == [stem("заварить"), stem("кофе")]


def _doc(i: int, title: str, text: str, domain: str) -> Doc:
    return Doc(id=i, title=title, text=text, headings=[], word_count=len(text.split()), published=None,
               updated=None, author=None, site_name=None, domain=domain)  # fmt: skip


def test_keyword_groups_let_russian_articles_match_their_variant() -> None:
    ru = _doc(1, "Как заварить кофе", "заварить кофе " * 50, "site.com.ua")
    cfg = RankConfig(use_embeddings=False)
    only_uk = score_documents([ru], ["заварити каву"], cfg)[0]
    both = score_documents(
        [ru],
        ["заварити каву", "заварить кофе"],
        cfg,
        keyword_groups=[["заварити каву"], ["заварить кофе"]],
    )[0]
    assert both.parts["title_headings"] > only_uk.parts["title_headings"]
    assert both.score > only_uk.score and "заварить кофе" in both.keywords_matched


def test_ukrainian_site_bonus() -> None:
    cfg = RankConfig(use_embeddings=False, ukrainian_site_bonus=5)
    a = _doc(1, "кава", "кава " * 50, "kava.com.ua")
    b = _doc(2, "кава", "кава " * 50, "kava.com")
    res = {r.id: r for r in score_documents([a, b], ["кава"], cfg, ukrainian_domains=[])}
    assert res[1].score - res[2].score == 5.0 and res[1].parts["ukrainian_bonus"] == 5


# --- translations end to end ---------------------------------------------------------------------

UK_URL = "https://kava-site.com.ua/statti/yak-pryhotuvaty-kavu"
RU_URL = "https://kava-site.com.ua/ru/statti/yak-pryhotuvaty-kavu"


async def _run_pair(
    engine, cfg: AppConfig, languages: list[str]
) -> tuple[dict[str, Candidate], list[Article]]:
    respx.get("https://kava-site.com.ua/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(UK_URL).mock(return_value=httpx.Response(200, html=fixture_html("pair_uk.html")))
    respx.get(RU_URL).mock(return_value=httpx.Response(200, html=fixture_html("pair_ru.html")))
    search = create_search(
        engine, primary_keyword="кава", language=languages[0], languages=languages, min_words=150
    )
    assert search.id is not None
    with Session(engine) as s:
        for u in (UK_URL, RU_URL):
            s.add(Candidate(search_id=search.id, url=u, normalized_url=normalize_url(u)))
        s.commit()
    await fetch_stage(engine, search.id, cfg)
    with Session(engine) as s:
        cands = {
            c.url: c for c in s.exec(select(Candidate).where(Candidate.search_id == search.id))
        }
        arts = list(s.exec(select(Article).where(Article.search_id == search.id)))
    return cands, arts


@respx.mock
async def test_translation_pair_keeps_primary_language(engine, cfg: AppConfig) -> None:
    cands, arts = await _run_pair(engine, cfg, ["uk", "ru"])
    kept = [a for a in arts if a.duplicate_of is None]
    assert [a.language for a in kept] == ["uk"]
    assert cands[RU_URL].status == CandidateStatus.SKIPPED
    assert "ru version of article" in (cands[RU_URL].skip_reason or "") and "uk version kept" in (
        cands[RU_URL].skip_reason or ""
    )


@respx.mock
async def test_translation_pair_respects_language_order_and_keep_option(
    engine, cfg: AppConfig
) -> None:
    _, arts = await _run_pair(engine, cfg, ["ru", "uk"])
    assert [a.language for a in arts if a.duplicate_of is None] == ["ru"]
    cfg.extract.keep_translations = True
    _, arts = await _run_pair(engine, cfg, ["uk", "ru"])
    assert sorted(a.language or "" for a in arts if a.duplicate_of is None) == ["ru", "uk"]


# --- migration ------------------------------------------------------------------------------------


def test_old_database_gets_new_columns(tmp_path) -> None:
    path = tmp_path / "old.db"
    get_engine(path)
    dispose_engine(path)
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE search DROP COLUMN languages")
        conn.execute("ALTER TABLE article DROP COLUMN alternates")
        conn.execute("ALTER TABLE search DROP COLUMN custom_queries")
        conn.execute("ALTER TABLE search DROP COLUMN only_custom_queries")
        conn.execute(
            "INSERT INTO search (created_at, primary_keyword, secondary_keywords, language, region, max_articles, date_filter, min_words, include_domains, blocked_domains, formats, output_dir, auto_save, provider, status, queries, stats, n_found, n_fetched, n_extracted, n_skipped, n_saved, keyword_variants, ukrainian_only) VALUES ('2026-01-01', 'old', '[]', 'uk', '', 5, 'any', 300, '[]', '[]', '[]', '', 0, 'searxng', 'done', '[]', '{}', 0,0,0,0,0, '{}', 0)"
        )
    eng = get_engine(path)
    with Session(eng) as s:
        old = s.exec(select(Search)).one()
    from contentfetch.db.models import accepted_languages

    assert old.languages == [] and accepted_languages(old) == ["uk"]
    assert old.custom_queries == [] and old.only_custom_queries is False
    dispose_engine(path)
