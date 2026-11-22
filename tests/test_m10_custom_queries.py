"""User-written search queries: language detection, query plan, batch CSV, end to end."""

from __future__ import annotations

import httpx
import respx
from sqlmodel import Session, select

from contentfetch.config import AppConfig, Secrets
from contentfetch.core.discovery import custom_query_plan, parse_custom_query
from contentfetch.core.jobs.batch import parse_batch_file
from contentfetch.core.pipeline import create_search, discovery_stage, rank_stage
from contentfetch.db.models import Article, Candidate, Search

KNOWN = ["uk", "ru", "en"]
NO_KEYS = Secrets(brave_api_key=None, tavily_api_key=None, serpapi_api_key=None)


def test_query_language_detection() -> None:
    langs = ["uk", "ru"]
    assert parse_custom_query("як обрати кавоварку для офісу", langs, KNOWN) == (
        "як обрати кавоварку для офісу",
        "uk",
    )
    assert parse_custom_query("лучшие кофеварки 2026", langs, KNOWN) == (
        "лучшие кофеварки 2026",
        "ru",
    )
    assert parse_custom_query("ru: кава або кофе", langs, KNOWN) == ("кава або кофе", "ru")
    # Only letters shared by both languages → first selected language.
    assert parse_custom_query("кавоварка ціна", ["ru", "uk"], KNOWN) == ("кавоварка ціна", "uk")
    assert (
        parse_custom_query("рейтинг кавоварок", langs, KNOWN)[1] == "uk"
    )  # unsure → first language
    assert parse_custom_query("как выбрать кофеварку", langs, KNOWN)[1] == "ru"
    assert parse_custom_query("купить кофеварку киев", langs, KNOWN)[1] == "ru"
    assert parse_custom_query("де купити кавоварку", langs, KNOWN)[1] == "uk"
    assert parse_custom_query("best coffee maker", ["uk", "en"], KNOWN) == (
        "best coffee maker",
        "en",
    )
    assert parse_custom_query("   ", langs, KNOWN) is None
    assert parse_custom_query("site: example", langs, KNOWN) == (
        "site: example",
        "uk",
    )  # not a language


def test_custom_plan_dedupes() -> None:
    plan = custom_query_plan(["кава  вдома", "кава вдома", "ru: кофе"], ["uk", "ru"], KNOWN)
    assert plan == [("кава вдома", "uk"), ("кофе", "ru")]


def test_batch_csv_queries_column() -> None:
    data = (
        "primary,queries,only_queries\n"
        'кава,"як обрати кавоварку; ru: как выбрать кофеварку",\n'
        ',"рейтинг кавоварок 2026",\n'
    ).encode()
    items, errors = parse_batch_file("k.csv", data)
    assert not errors
    assert items[0].primary == "кава"
    assert items[0].overrides["custom_queries"] == [
        "як обрати кавоварку",
        "ru: как выбрать кофеварку",
    ]
    assert items[0].overrides["only_custom_queries"] is False
    # No keyword: the query names the search and only the user's queries are used.
    assert items[1].primary == "рейтинг кавоварок 2026"
    assert items[1].overrides["only_custom_queries"] is True


def _searx_recorder() -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.params["q"], request.url.params["language"]))
        return httpx.Response(
            200, json={"results": [{"url": "https://site.com.ua/a", "title": "t", "content": ""}]}
        )

    respx.get("http://localhost:8888/search").mock(side_effect=handler)
    return sent


@respx.mock
async def test_custom_queries_run_first_then_automatic(engine, cfg: AppConfig) -> None:
    sent = _searx_recorder()
    cfg.search.max_pages_per_query = 1
    s = create_search(engine, primary_keyword="кавоварка", language="uk", languages=["uk", "ru"],
                      custom_queries=["як обрати кавоварку для офісу", "ru: лучшие кофеварки"])  # fmt: skip
    assert s.id is not None
    await discovery_stage(engine, s.id, cfg, NO_KEYS)
    assert sent[:2] == [("як обрати кавоварку для офісу", "uk"), ("лучшие кофеварки", "ru")]
    assert ("кавоварка", "uk") in sent and len(sent) > 2


@respx.mock
async def test_only_custom_queries(engine, cfg: AppConfig) -> None:
    sent = _searx_recorder()
    cfg.search.max_pages_per_query = 1
    s = create_search(engine, primary_keyword="рейтинг кавоварок 2026", language="uk",
                      languages=["uk", "ru"], custom_queries=["рейтинг кавоварок 2026"],
                      only_custom_queries=True)  # fmt: skip
    assert s.id is not None
    await discovery_stage(engine, s.id, cfg, NO_KEYS)
    assert sent == [("рейтинг кавоварок 2026", "uk")]
    with Session(engine) as ses:
        search = ses.get(Search, s.id)
    assert search is not None and search.queries == ["рейтинг кавоварок 2026"]


def test_custom_queries_count_for_ranking(engine, cfg: AppConfig) -> None:
    s = create_search(engine, primary_keyword="кава", language="uk", languages=["uk"],
                      custom_queries=["ріжкова кавоварка для офісу"], max_articles=1)  # fmt: skip
    assert s.id is not None
    with Session(engine) as ses:
        for i, title in enumerate(["Ріжкова кавоварка для офісу", "Інша тема"]):
            c = Candidate(
                search_id=s.id, url=f"https://s{i}.com.ua/a", normalized_url=f"s{i}.com.ua/a"
            )
            ses.add(c)
            ses.commit()
            ses.add(Article(search_id=s.id, candidate_id=c.id, url=c.url, final_url=c.url, title=title,
                            text=(title + " ") * 40, word_count=200, domain=f"s{i}.com.ua"))  # fmt: skip
        ses.commit()
    rank_stage(engine, s.id, cfg)
    with Session(engine) as ses:
        top = ses.exec(select(Article).where(Article.rank == 1)).one()
    assert top.title == "Ріжкова кавоварка для офісу"
    assert "ріжкова кавоварка для офісу" in top.keywords_matched
