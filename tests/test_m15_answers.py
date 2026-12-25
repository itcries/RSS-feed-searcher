"""Material for the prompt: short answers to the query, only about Ukraine, no whole articles."""

from __future__ import annotations

from types import SimpleNamespace

from contentfetch.config import RankConfig
from contentfetch.core.discovery import filter_reason, generate_queries, russian_page_reason
from contentfetch.core.write.answers import find_answers, focus_brief, passages
from contentfetch.core.write.brief import Source, build_brief
from contentfetch.core.write.prompts import PromptOptions, build_system_prompt, build_user_message
from contentfetch.core.write.service import off_country, pick_sources

LEXICAL = RankConfig(use_embeddings=False)
RU_WIKI = (
    "На конец XIX столетия в Российской империи при мобилизации офицерам выдавали от 50 до 250 "
    "рублей. По закону граждан РФ призывают военкоматы, а порядок задан правительством России."
)


def _src(n: int, md: str, language: str = "uk") -> Source:
    return Source(n=n, title=f"T{n}", url=f"https://s{n}.ua/", domain=f"s{n}.ua", site_name=None,
                  language=language, published=None, word_count=len(md.split()), markdown=md,
                  text=md)  # fmt: skip


def test_pages_about_russia_are_dropped() -> None:
    wiki = "https://ru.wikipedia.org/wiki/%D0%9C"
    assert russian_page_reason(wiki) and russian_page_reason("https://pravo.ru/a")
    assert russian_page_reason("https://law.com/a", RU_WIKI)
    ok = (
        "Повномасштабне вторгнення рф триває. В Україні ТЦК діє за законом, штраф 17 000 грн, "
        "скаргу розглядає суд України."
    )
    assert russian_page_reason("https://law.com/a", ok) is None
    assert russian_page_reason("https://ru.osvita.ua/a") is None  # a Ukrainian site in Russian
    assert filter_reason(wiki, [], [], False, ukrainian_only=True, ukrainian_domains=[])

    def art(url: str, text: str = ok) -> SimpleNamespace:
        return SimpleNamespace(url=url, final_url=url, title="", text=text)

    assert off_country(art(wiki)) and off_country(art("https://uk.wikipedia.org/wiki/x"))  # type: ignore[arg-type]
    assert off_country(art("https://sud.ua/a")) is None  # type: ignore[arg-type]


def test_only_answers_reach_the_prompt() -> None:
    md = (
        "# Незаконна мобілізація\n\n## Історія\n\n"
        + "Перші армії виникли дуже давно, і з того часу їх устрій багато разів змінювався. " * 20
        + "\n\n## Скільки часу є на оскарження?\n\nПозов про незаконну мобілізацію треба подати "
        "до адміністративного суду протягом 1 місяця з дня порушення.\n\n"
        "Телефонуйте: наші адвокати оскаржать незаконну мобілізацію, якщо строк ще не минув."
    )
    brief = build_brief("незаконна мобілізація", [_src(1, md)])
    focus_brief(brief, ["оскарження мобілізації"], 200, LEXICAL)
    assert [f.n for f in brief.answers] == [1]
    assert brief.answers[0].text.startswith("Скільки часу є на оскарження? Позов")
    msg = build_user_message(brief)
    assert "протягом 1 місяця" in msg and "Перші армії" not in msg and "Телефонуйте" not in msg
    assert len(msg.split()) < 120


def test_answers_keep_the_word_limit_and_do_not_repeat() -> None:
    same = "Скаргу на постанову суду треба подати протягом 10 днів з дня її винесення."
    srcs = [_src(i, same + (f" Копію рішення номер {i} видає суд." if i > 2 else "")) for i in range(1, 9)]  # fmt: skip
    got = find_answers(["скарга на постанову"], srcs, 40, LEXICAL)
    assert got and sum(len(f.text.split()) for f in got) <= 40
    assert sum(same == f.text for f in got) == 1
    assert find_answers(["рецепт борщу"], srcs, 500, LEXICAL) == []


def test_passages_keep_law_references_whole_and_drop_wiki_marks() -> None:
    [p] = passages(
        _src(1, "За ч. 1 ст. 130 КУпАП суд призначає штраф<sup>[\\[2\\]](https://x)</sup> і "
                "забирає права, якщо вину доведено.")
    )  # fmt: skip
    assert p.text.startswith("За ч. 1 ст. 130 КУпАП") and "sup" not in p.text and "[" not in p.text


def test_prompt_asks_for_answers_entities_and_ukraine_only() -> None:
    p = build_system_prompt(
        PromptOptions(language="uk", keyword="незаконна мобілізація", template="", words=1500,
                      add_sources=False, research=True, lsi=["строк оскарження"])
    )  # fmt: skip
    assert "## Головне: відповідь на запитання" in p
    assert "На яке запитання читача воно відповідає?" in p
    assert "## Сутності навколо ключів" in p and "строк оскарження" in p
    assert "## Лише Україна" in p and "шукай запитанням" in p
    assert "<sources>" not in p and "повні тексти" not in p


def test_queries_are_questions_and_own_keys_are_not_glued() -> None:
    q = generate_queries(
        "незаконна мобілізація", ["оскарження призову", "позов"],
        ["{kw}", "{kw} що робити", "{kw} строки"], None, 10,
    )  # fmt: skip
    assert q == [
        "незаконна мобілізація", "оскарження призову", "незаконна мобілізація що робити",
        "незаконна мобілізація позов", "незаконна мобілізація строки",
    ]  # fmt: skip


def test_sources_in_the_article_language_come_first() -> None:
    def art(i: int, lang: str, score: float) -> SimpleNamespace:
        return SimpleNamespace(id=i, language=lang, score=score, url=f"https://s{i}.ua/",
                               final_url="", title="", text="Суд України")  # fmt: skip

    arts = [art(1, "ru", 95), art(2, "uk", 80), art(3, "uk", 70), art(4, "uk", 5)]
    assert pick_sources(arts, "uk", 3) == [2, 3, 1]  # type: ignore[arg-type]


def test_prompt_goes_from_questions_to_blocks_and_components() -> None:
    p = build_system_prompt(PromptOptions(language="uk", keyword="x", template="", words=1500,
                                          add_sources=False))  # fmt: skip
    assert "Ключ → запитання користувача → інформаційні блоки → компоненти" in p
    for rule in ("→ таблиця;", "→ пояснення та схема", "→ порівняння в таблиці або каталог"):
        assert rule in p, rule
    assert p.index("## Від запитань до блоків") < p.index("## Структура і форма")
