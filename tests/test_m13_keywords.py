"""Keyword research: expansions, autocomplete parsing, filtering, popularity, intent, clusters."""

from __future__ import annotations

import httpx
import pytest
import respx

from contentfetch.core import keywords as kw
from contentfetch.core.keywords import classify_intent, expansions, research

SUGGEST = {
    "оскарження влк": ["оскарження влк зразок", "оскарження влк ціна", "погода київ"],
    "оскарження влк ": ["оскарження влк зразок", "оскарження влк до суду", "оскарження влк строк"],
    "як оскарження влк": ["як оскарження влк робиться", "як оскаржити влк"],
    "чи оскарження влк": ["чи можна оскаржити влк"],
}


@pytest.fixture(autouse=True)
def _no_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kw, "_embed", lambda texts: None)


def test_expansions() -> None:
    ex = expansions("Оскарження  ВЛК", "uk")
    assert ex[0] == ("оскарження влк", "seed") and ("як оскарження влк", "question") in ex
    assert ("оскарження влк ґ", "alphabet") in ex
    assert len([e for e in ex if e[1] == "alphabet"]) == 32
    assert all(label != "alphabet" for _, label in expansions("x", "uk", alphabet=False))
    assert ("как обжалование ввк", "question") in expansions("обжалование ввк", "ru")


def test_intent() -> None:
    assert classify_intent("оскарження влк ціна київ") == "commercial"
    assert classify_intent("адвокат по влк відгуки") == "commercial"
    assert classify_intent("як оскаржити влк") == "informational"
    assert classify_intent("оскарження влк зразок заяви") == "informational"
    assert classify_intent("резерв+ влк") == "navigational"
    assert classify_intent("оскарження влк мвс") == "mixed"


@respx.mock
async def test_research_collects_ranks_and_filters() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        q = request.url.params["q"]
        assert request.url.params["language"] == "uk-UA"
        return httpx.Response(200, json=[q, SUGGEST.get(q, []), [], []])

    respx.get("http://sx/autocompleter").mock(side_effect=reply)
    words, errors = await research({"uk": "оскарження влк"}, "http://sx", alphabet=False)
    assert errors == 0
    by = {k.keyword: k for k in words}
    assert "погода київ" not in by  # shares no word with the seed
    assert "як оскарження влк робиться" not in by  # only completes the phrase we typed
    assert words[0].keyword == "оскарження влк зразок" and words[0].popularity == 100
    assert by["оскарження влк зразок"].hits == 2
    assert by["як оскаржити влк"].question and by["як оскаржити влк"].intent == "informational"
    assert by["оскарження влк ціна"].intent == "commercial"
    assert by["чи можна оскаржити влк"].sources == ["question"]
    # Clusters are built from what each keyword adds to the seed.
    assert by["оскарження влк до суду"].cluster == "оскарження влк до суду"
    assert by["оскарження влк зразок"].cluster != by["оскарження влк ціна"].cluster


@respx.mock
async def test_research_counts_errors_and_plain_list_format() -> None:
    calls = {"n": 0}

    def reply(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500)
        return httpx.Response(200, json=["відстрочка батькам", "відстрочка батькам 3 дітей"])

    respx.get("http://sx/autocompleter").mock(side_effect=reply)
    words, errors = await research({"uk": "відстрочка"}, "http://sx", alphabet=False)
    assert errors == 1 and {k.keyword for k in words} >= {"відстрочка батькам"}


def test_difficulty_estimate() -> None:
    from contentfetch.core.difficulty import estimate, label_for, opportunity, site_tier

    assert site_tier("https://zakon.rada.gov.ua/laws/x") == "official"
    assert site_tier("https://army.gov.ua/a") == "official"
    assert site_tier("https://tsn.ua/a") == "big media"
    assert site_tier("https://sud.ua/a") == "legal portal"
    assert site_tier("https://www.facebook.com/x") == "forum/social"
    assert site_tier("https://inseinin.com.ua/a") == "site"
    strong = [{"url": f"https://{d}/a", "title": "Оскарження ВЛК: ціна послуг"}
              for d in ["zakon.rada.gov.ua", "tsn.ua", "sud.ua", "unian.ua", "mod.gov.ua"] * 2]  # fmt: skip
    weak = [{"url": f"https://site{i}.com.ua/a", "title": "Як пройти ВЛК"} for i in range(6)]
    hard, easy = estimate("оскарження влк ціна", strong), estimate("оскарження влк ціна", weak)
    assert hard.score > 70 and hard.label == "very hard" and hard.targeting == 1.0
    assert easy.score < 30 and easy.label == "easy" and easy.targeting == 0
    assert easy.results == 6 and easy.top[0]["tier"] == "site"
    assert estimate("x", []).label == "unknown"
    assert label_for(45) == "medium" and opportunity(80, 25) == 60.0


@respx.mock
async def test_difficulty_check_via_searxng() -> None:
    from contentfetch.core.difficulty import check

    respx.get("http://sx/search").mock(
        side_effect=[
            httpx.Response(200, json={"results": [{"url": "https://a.com.ua/x", "title": "t"}]}),
            httpx.Response(
                200, json={"results": [], "unresponsive_engines": [["google", "CAPTCHA"]]}
            ),
        ]
    )
    res = await check([("k1", "uk"), ("k2", "uk")], "http://sx", delay=0)
    assert res[0].results == 1 and not res[0].error
    assert "rate-limiting" in res[1].error


def test_variants_clusters_and_excel() -> None:
    import io

    import openpyxl

    from contentfetch.core.keywords import cluster_table, mark_variants, suggested_page, to_excel

    rows = [
        {"keyword": "оскарження влк", "language": "uk", "popularity": 90, "cluster": "A",
         "intent": "mixed", "question": False},
        {"keyword": "влк оскарження", "language": "uk", "popularity": 40, "cluster": "A",
         "intent": "mixed", "question": False},
        {"keyword": "оскарження влк ціна", "language": "uk", "popularity": 50, "cluster": "B",
         "intent": "commercial", "question": False, "difficulty": 20.0},
        {"keyword": "як оскаржити влк", "language": "uk", "popularity": 60, "cluster": "C",
         "intent": "informational", "question": True},
    ]  # fmt: skip
    mark_variants(rows)
    assert rows[1]["variant_of"] == "оскарження влк" and rows[0]["variant_of"] == ""
    table = {c["cluster"]: c for c in cluster_table(rows)}
    assert table["A"]["keywords"] == 2 and table["A"]["main_keyword"] == "оскарження влк"
    assert table["B"]["suggested_page"] == "Service / landing page"
    assert table["B"]["priority"] == round(50 * 0.8 * 1.2, 1) and table["B"]["avg_difficulty"] == 20
    assert suggested_page("informational", 3, 6) == "Article + FAQ"
    wb = openpyxl.load_workbook(io.BytesIO(to_excel(rows)))
    assert wb.sheetnames == ["Keywords", "Clusters", "Questions"]
    assert wb["Keywords"].max_row == 5 and wb["Questions"].max_row == 2


def test_modifier_expansion() -> None:
    ex = expansions("оскарження влк", "uk", alphabet=False, modifiers=True)
    assert ("оскарження влк ціна", "modifier") in ex and ("оскарження влк київ", "modifier") in ex
    assert not any(label == "modifier" for _, label in expansions("x", "uk", alphabet=False))
