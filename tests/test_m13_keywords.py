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
