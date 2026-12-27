"""Site index, cannibalisation, internal links, competitor gaps, SEO checklist, schema,
legal freshness, rank tracking, content plan."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import respx
from sqlmodel import Session, select

from contentfetch.config import AppConfig
from contentfetch.core import plan, ranktrack, sites
from contentfetch.core.write import freshness
from contentfetch.core.write.prompts import (
    PromptOptions,
    build_system_prompt,
    build_translation_prompt,
)
from contentfetch.core.write.schema import faq_pairs, json_ld, json_ld_script, to_html
from contentfetch.core.write.seo_check import check_draft, fix_instructions, score
from contentfetch.db.models import (
    Draft,
    KeywordResearch,
    PlanItem,
    RankCheck,
    SitePage,
    TrackedKeyword,
)

SITEMAP_INDEX = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://ex.ua/post-sitemap.xml</loc></sitemap></sitemapindex>"""
POSTS = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://ex.ua/blog/vlk-74</loc><lastmod>2026-10-01</lastmod></url>
<url><loc>https://ex.ua/ru/blog/vlk-74</loc><lastmod>2026-10-01</lastmod></url>
<url><loc>https://ex.ua/tag/vlk/</loc></url>
<url><loc>https://ex.ua/blog/vidstrochka</loc><lastmod>null</lastmod></url></urlset>"""


def _page(title: str, h1: str) -> str:
    return (f"<html><head><title>{title} | Ex</title><meta name='description' content='Опис'>"
            f"</head><body><h1>{h1}</h1><p>текст</p></body></html>")  # fmt: skip


# --- site index ----------------------------------------------------------------------------


def test_parse_sitemap_and_meta() -> None:
    pages, children = sites.parse_sitemap(SITEMAP_INDEX)
    assert pages == [] and children == ["https://ex.ua/post-sitemap.xml"]
    pages, _ = sites.parse_sitemap(POSTS)
    assert ("https://ex.ua/blog/vlk-74", "2026-10-01") in pages
    t, h1, desc = sites.page_meta(
        _page("Оскарження ВЛК за ст. 74", "Стаття 74 ВЛК"), "https://ex.ua/a"
    )
    assert t == "Оскарження ВЛК за ст. 74" and h1 == "Стаття 74 ВЛК" and desc == "Опис"
    assert sites.normalize_site("www.Ex.ua/x") == "https://www.ex.ua"


@respx.mock
async def test_index_site(engine, cfg: AppConfig) -> None:
    cfg.site.url = "https://ex.ua"
    respx.get("https://ex.ua/robots.txt").mock(return_value=httpx.Response(
        200, text="User-agent: *\nSitemap: https://ex.ua/sitemap_index.xml",
        headers={"content-type": "text/plain"}))  # fmt: skip
    respx.get("https://ex.ua/sitemap_index.xml").mock(return_value=httpx.Response(
        200, content=SITEMAP_INDEX, headers={"content-type": "application/xml"}))  # fmt: skip
    respx.get("https://ex.ua/post-sitemap.xml").mock(return_value=httpx.Response(
        200, content=POSTS, headers={"content-type": "application/xml"}))  # fmt: skip
    for p in sites.SITEMAP_PATHS:
        if p != "/sitemap_index.xml":
            respx.get("https://ex.ua" + p).mock(return_value=httpx.Response(404))
    respx.get("https://ex.ua/blog/vlk-74").mock(return_value=httpx.Response(
        200, html=_page("Оскарження ВЛК за статтею 74", "Стаття 74 ВЛК: як оскаржити")))  # fmt: skip
    respx.get("https://ex.ua/blog/vidstrochka").mock(return_value=httpx.Response(
        200, html=_page("Відстрочка по догляду за батьками", "Відстрочка по догляду")))  # fmt: skip
    n = await sites.index_site(engine, cfg, "ex.ua", own=True)
    assert n == 2  # /ru/ copy and /tag/ page left out
    ours = sites.site_pages(engine, own=True)
    assert {p.url for p in ours} == {"https://ex.ua/blog/vlk-74", "https://ex.ua/blog/vidstrochka"}


def _sp(url: str, title: str, own: bool = True) -> SitePage:
    return SitePage(site="ex.ua", own=own, url=url, title=title, h1=title)


def test_cannibalisation_links_and_gaps() -> None:
    ours = [_sp("https://ex.ua/a", "Оскарження рішення ВЛК: строки і суд"),
            _sp("https://ex.ua/b", "Відстрочка по догляду за батьками")]  # fmt: skip
    m = sites.covering_page("оскарження рішення влк", ours)
    assert m is not None and m.url == "https://ex.ua/a"
    assert sites.covering_page("штраф ТЦК", ours) is None
    links = sites.related_pages("як оскаржити рішення влк у суді, строки оскарження", ours)
    assert [x.url for x in links] == ["https://ex.ua/a"]
    comp = [_sp("https://c.ua/1", "Штраф ТЦК: як оскаржити", own=False),
            _sp("https://c.ua/2", "Оскарження рішення ВЛК у суді", own=False)]  # fmt: skip
    gaps = sites.competitor_gaps(comp, [p.title for p in ours])
    assert [p.url for p, _ in gaps] == ["https://c.ua/1"]
    assert sites.topic_of(_sp("x", "Штраф ТЦК: як оскаржити | Сайт")) == "Штраф ТЦК: як оскаржити"


# --- SEO checklist, schema ------------------------------------------------------------------------

GOOD = (
    """# Оскарження рішення ВЛК: строки й суд

## Коротко про головне
- Оскарження рішення ВЛК можливе в суді.

Оскарження рішення ВЛК починається з копії постанови. """
    + ("Текст про процедуру. " * 60)
    + """

## Як подати оскарження рішення ВЛК
"""
    + ("Пояснення кроків. " * 80)
    + """

## Як «Моє Право» допоможе
Ми допоможемо.

## Строки
"""
    + ("Оскарження рішення ВЛК має строки. " + "Деталі. " * 40)
    + """

## Часті питання
### Чи можна оскаржити рішення ВЛК?
Так, у суді.

### Скільки триває розгляд?
Зазвичай кілька тижнів.
"""
)


def test_seo_checklist() -> None:
    checks = check_draft(GOOD, "оскарження рішення влк", "Оскарження рішення ВЛК: строки", "к" * 140,
                         ["строки оскарження"], ["копія постанови"], "Юридична компанія «Моє Право»")  # fmt: skip
    by = {c.name: c for c in checks}
    assert by["One H1"].ok and by["Main keyword in H1"].ok and by["«Коротко про головне» block"].ok
    assert (
        by["FAQ block"].ok
        and by["How we help section"].ok
        and by["Meta title ≤ 60 chars with the keyword"].ok
    )
    bad = check_draft("Текст без заголовків", "оскарження влк")
    assert score(bad) < 30 and "H1" in fix_instructions(bad)


def test_schema_and_html() -> None:
    pairs = faq_pairs(GOOD)
    assert pairs == [("Чи можна оскаржити рішення ВЛК?", "Так, у суді."),
                     ("Скільки триває розгляд?", "Зазвичай кілька тижнів.")]  # fmt: skip
    items = json_ld(title="T", description="D", markdown_text=GOOD, language="uk",
                    site_url="https://ex.ua", about="Юридична компанія «Моє Право».",
                    published=datetime(2026, 11, 23, tzinfo=UTC))  # fmt: skip
    types = [i["@type"] for i in items]
    assert types == ["Article", "FAQPage", "LegalService"]
    assert items[2]["name"] == "Моє Право" and items[0]["datePublished"] == "2026-11-23"
    assert '<script type="application/ld+json">' in json_ld_script(items)
    html = to_html(GOOD)
    assert "<h1>" not in html and "<h2>Коротко про головне</h2>" in html


# --- prompts ---------------------------------------------------------------------------------------


def test_internal_links_and_translation_prompts() -> None:
    p = build_system_prompt(PromptOptions(language="uk", keyword="влк", template="", words=900,
                                          add_sources=False,
                                          internal_links=[("Оскарження ВЛК", "https://ex.ua/a")]))  # fmt: skip
    assert "## Внутрішня перелінковка" in p and "https://ex.ua/a" in p
    assert "посилання на [послугу]" in p and "не «тут»" in p
    t = build_translation_prompt("ru", "обжалование ВВК")
    assert (
        "Адаптуй статтю російською" in t and "«обжалование ВВК»" in t and "«Коротко о главном»" in t
    )


# --- legal freshness ---------------------------------------------------------------------------------


def test_legal_refs_and_claims() -> None:
    md = ("Згідно з наказом МОУ № 402 та постановою КМУ № 560, за п. 13 ч. 1 ст. 23 Закону. "
          "Строк — 30 днів. Судовий збір 1 331,20 грн.")  # fmt: skip
    refs = freshness.legal_refs(md)
    assert any("402" in r for r in refs) and any("560" in r for r in refs)
    assert any("ст. 23" in r for r in refs)
    claims = freshness.key_claims(md)
    assert any("30 днів" in c for c in claims) and any("грн" in c for c in claims)


class _FakeStream:
    def __init__(self, text: str) -> None:
        self.final = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text, citations=None)],
            stop_reason="end_turn", model="m",
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100, server_tool_use=None),
        )  # fmt: skip

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def __iter__(self) -> Any:
        return iter([])

    def get_final_message(self) -> Any:
        return self.final


def test_freshness_check_and_due(engine, cfg: AppConfig) -> None:
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
        stream=lambda **kw: _FakeStream("STATUS: UPDATE\n- Наказ № 402 змінено"))))  # fmt: skip
    d = Draft(search_id=1, markdown="Наказ МОУ № 402. Строк 30 днів.", status="published",
              created_at=datetime.now(UTC) - timedelta(days=40))  # fmt: skip
    status, notes, cost = freshness.check_draft(cfg, "key", d, client=client)
    assert status == "update" and "402" in notes and cost > 0
    assert (
        freshness.check_draft(
            cfg, "key", Draft(search_id=1, markdown="Просто текст"), client=client
        )[0]
        == "ok"
    )
    from contentfetch.db.models import Search

    with Session(engine) as s:
        s.add(Search(primary_keyword="x"))
        s.commit()
        s.add(d)
        s.commit()
        s.refresh(d)
    assert [x.id for x in freshness.due_drafts(engine, cfg)] == [d.id]
    freshness.save_result(engine, d.id, status, notes, cost)
    assert freshness.due_drafts(engine, cfg) == []


# --- rank tracking ------------------------------------------------------------------------------------


@respx.mock
async def test_rank_tracking(engine, cfg: AppConfig) -> None:
    cfg.site.url = "https://ex.ua"
    cfg.site.rank_pages = 2
    page1 = {"results": [{"url": f"https://other{i}.ua/x"} for i in range(10)]}
    page2 = {"results": [{"url": "https://other.ua/y"}, {"url": "https://www.ex.ua/blog/vlk"}]}
    respx.get("http://localhost:8888/search").mock(
        side_effect=lambda r: httpx.Response(
            200, json=page1 if r.url.params["pageno"] == "1" else page2
        )
    )
    assert ranktrack.add_keywords(engine, ["Оскарження ВЛК", "оскарження влк", ""]) == 1
    assert ranktrack.due(engine, cfg)
    import contentfetch.core.ranktrack as rt

    async def _no_sleep(_: float) -> None:
        return None

    rt.asyncio.sleep = _no_sleep  # type: ignore[assignment]
    try:
        assert await ranktrack.check_all(engine, cfg) == 1
    finally:
        import asyncio as _a

        rt.asyncio.sleep = _a.sleep  # type: ignore[assignment]
    h = ranktrack.history(engine)
    assert h[0]["position"] == 12 and h[0]["url"] == "https://www.ex.ua/blog/vlk"
    assert not ranktrack.due(engine, cfg)
    cfg.site.track_weekly = False
    assert not ranktrack.due(engine, cfg, now=datetime.now(UTC) + timedelta(days=30))
    with Session(engine) as s:
        assert s.exec(select(TrackedKeyword)).one().keyword == "оскарження влк"
        assert len(s.exec(select(RankCheck)).all()) == 1


# --- content plan ---------------------------------------------------------------------------------------


def test_plan_from_research(engine) -> None:
    rows = [
        {"keyword": "оскарження влк строк", "language": "uk", "popularity": 80, "cluster": "оскарження влк строк",
         "difficulty": 30.0},
        {"keyword": "скільки днів на оскарження влк", "language": "uk", "popularity": 40,
         "cluster": "оскарження влк строк"},
        {"keyword": "оскарження влк ціна", "language": "uk", "popularity": 60, "cluster": "оскарження влк ціна",
         "difficulty": 80.0},
        {"keyword": "оскарження влк форум", "language": "uk", "popularity": 5, "cluster": "оскарження влк форум"},
    ]  # fmt: skip
    run = KeywordResearch(id=1, seeds={"uk": "оскарження влк"}, keywords=rows)
    with Session(engine) as s:
        s.add(
            SitePage(
                site="ex.ua",
                own=True,
                url="https://ex.ua/cina",
                title="Оскарження ВЛК: ціна послуг",
            )
        )
        s.commit()
    items = plan.items_from_research(engine, run, max_items=10, min_popularity=10)
    assert [i.main_keyword for i in items] == ["оскарження влк строк", "оскарження влк ціна"]
    assert items[0].keywords == ["оскарження влк строк", "скільки днів на оскарження влк"]
    assert items[0].opportunity == 56.0 and items[1].existing_url == "https://ex.ua/cina"
    assert [
        i.main_keyword for i in plan.items_from_research(engine, run, 10, 10, skip_existing=True)
    ] == ["оскарження влк строк"]
    assert plan.add_items(engine, items) == 2
    listed = plan.list_items(engine)
    assert [i.priority for i in listed] == [1, 2] and listed[0].status == "planned"
    # Already planned keywords are not proposed again.
    assert plan.items_from_research(engine, run, 10, 10) == []
    with Session(engine) as s:
        assert len(s.exec(select(PlanItem)).all()) == 2


async def test_plan_job_writes_and_respects_cost_limit(engine, cfg: AppConfig, monkeypatch) -> None:
    from contentfetch.config import Secrets
    from contentfetch.core.write import service
    from contentfetch.db.models import Job, JobKind, Search

    with Session(engine) as s:
        search = Search(primary_keyword="влк")
        s.add(search)
        s.commit()
        s.refresh(search)
        search_id = search.id
        a = PlanItem(main_keyword="влк строк", keywords=["влк строк"], batch="b1")
        b = PlanItem(main_keyword="влк ціна", keywords=["влк ціна"], batch="b1")
        s.add(a)
        s.add(b)
        s.commit()
        s.refresh(a)
        s.refresh(b)
    written: list[str] = []

    def fake_write(
        engine_, cfg_, key, search_, sources, keyword, language, seo, plan_item_id=None, **_
    ):
        with Session(engine_) as s:
            d = Draft(search_id=search_.id, keyword=keyword, markdown="# x", cost_usd=0.6,
                      plan_item_id=plan_item_id)  # fmt: skip
            s.add(d)
            s.commit()
            s.refresh(d)
        written.append(keyword)
        return d, None

    monkeypatch.setattr(service, "best_sources", lambda e, sid, n=6, min_score=30: [1, 2])
    monkeypatch.setattr(service, "write_draft", fake_write)

    async def no_search(*a: Any, **k: Any) -> None:
        return None

    secrets = Secrets(anthropic_api_key="k")  # type: ignore[arg-type]
    for item, expect in ((a, "written"), (b, "skipped")):
        job = Job(kind=JobKind.PLAN, search_id=search_id,
                  payload={"plan_item_id": item.id, "batch": "b1", "cost_limit": 0.5})  # fmt: skip
        await plan.run_plan_job(engine, job, cfg, secrets, lambda: False, no_search)
        with Session(engine) as s:
            got = s.get(PlanItem, item.id)
        assert got is not None and got.status == expect, got.error
    assert written == ["влк строк"]  # the second one hit the $0.50 limit


def test_ai_search_prompt_and_checks() -> None:
    from contentfetch.core.write.seo_check import ai_search_checks

    p = build_system_prompt(PromptOptions(language="uk", keyword="x", template="", words=900,
                                          add_sources=False))  # fmt: skip
    assert "Відповіді-кластери" in p and "40–60" in p and "самодостатнє" in p
    off = build_system_prompt(PromptOptions(language="uk", keyword="x", template="", words=900,
                                            add_sources=False, ai_search=False))  # fmt: skip
    assert "Для AI-пошуку" not in off
    good = ("# Аліменти\n\n## Коротко про головне\n- пункт\n\n"
            "Аліменти на дитину — це обовʼязкові виплати одного з батьків на утримання дитини, "
            "які суд визначає часткою від доходу або твердою сумою станом на дату рішення.\n\n"
            "## Скільки становлять аліменти?\n\nРозмір аліментів на одну дитину суд найчастіше "
            "визначає як чверть доходу платника, але не менше мінімального рівня, встановленого "
            "законом для дитини відповідного віку.\n\n1. Подайте заяву.\n2. Дочекайтеся рішення.\n")  # fmt: skip
    by = {c.name: c for c in ai_search_checks(good, "аліменти на дитину")}
    assert by["AI: answer-first opening (40–80 words, with the key)"].ok
    assert by["AI: sections start with a direct answer"].ok
    assert by["AI: question-style headings (40%+)"].ok and by["AI: numbered steps or a table"].ok
    assert by["AI: freshness («станом на …»)"].ok
    bad = "# X\n\nЦе дуже важливо.\n\nЦе теж.\n\n## Деталі\n\n- пункт\n"
    by2 = {c.name: c for c in ai_search_checks(bad, "аліменти")}
    assert (
        not by2["AI: self-contained paragraphs"].ok
        and not by2["AI: sections start with a direct answer"].ok
    )


def test_link_candidates_pick_service_via_case_category() -> None:
    pages = [
        SitePage(site="ex.ua", own=True, url="https://ex.ua/posluhy", title="Послуги",
                 description="Військове, сімейне, кримінальне право, кредити"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/posluhy/viyskoviy",
                 title="Військовий адвокат", description="Допомога військовослужбовцям"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/posluhy/kredyty",
                 title="Адвокат по кредитах", description="Оскарження боргів, кредити"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/cases/viiskovi",
                 title="Успішні військові справи"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/cases/viiskovi/shtraf",
                 title="Скасування штрафу ТЦК — 34 000 грн"),
    ]  # fmt: skip
    links = sites.link_candidates("штраф тцк за неявку за повісткою", pages)
    # The service page never mentions ТЦК; the case's category page connects it to the military one.
    assert links[0].url == "https://ex.ua/posluhy/viyskoviy"
    assert "https://ex.ua/cases/viiskovi/shtraf" in [m.url for m in links]
    # «оскарження» alone must not pick the credits page.
    first = sites.link_candidates("оскарження рішення влк", pages)[0]
    assert first.url != "https://ex.ua/posluhy/kredyty"
    assert sites.link_candidates("розлучення", pages)[0].url == "https://ex.ua/posluhy"


def test_exact_match_and_key_rules() -> None:
    from contentfetch.core.write.seo_check import exact_count

    md = "# Оскарження рішення ВЛК\n\nОскарження рішення ВЛК: як. Оскаржити рішення ВЛК можна."
    assert exact_count(md, "оскарження рішення влк") == 2
    p = build_system_prompt(PromptOptions(language="uk", keyword="ключ", template="", words=900,
                                          add_sources=False, seo_keys=["інший ключ"]))  # fmt: skip
    assert "Пряме входження" in p and "Розбавлені входження" in p and "150–250" in p
    assert "одне пряме входження" in p and "обовʼязково використай кожен" in p


@respx.mock
async def test_sync_site_adds_new_and_removes_gone_pages(engine, cfg: AppConfig) -> None:
    with Session(engine) as s:
        s.add(SitePage(site="ex.ua", own=True, url="https://ex.ua/old", title="Стара сторінка"))
        s.add(SitePage(site="ex.ua", own=True, url="https://ex.ua/blog/a", title="Стаття А"))
        s.commit()
    sm = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://ex.ua/blog/a</loc></url><url><loc>https://ex.ua/blog/raport</loc></url></urlset>"""
    respx.get("https://ex.ua/robots.txt").mock(return_value=httpx.Response(
        200, text="Sitemap: https://ex.ua/sitemap.xml", headers={"content-type": "text/plain"}))  # fmt: skip
    route = respx.get("https://ex.ua/sitemap.xml").mock(return_value=httpx.Response(
        200, content=sm, headers={"content-type": "application/xml"}))  # fmt: skip
    respx.get("https://ex.ua/blog/raport").mock(return_value=httpx.Response(
        200, html=_page("Як подати та підготувати рапорт", "Як подати рапорт на звільнення")))  # fmt: skip
    added, removed, total = await sites.sync_site(engine, cfg, "ex.ua")
    assert (added, removed, total) == (1, 1, 2)
    assert {p.url for p in sites.site_pages(engine, own=True)} == {
        "https://ex.ua/blog/a", "https://ex.ua/blog/raport"}  # fmt: skip
    await sites.sync_site(engine, cfg, "ex.ua")
    assert route.call_count == 2  # the sitemap itself is never served from the cache


def test_other_topics_and_cluster_prompt(engine) -> None:
    from contentfetch.core.write.service import other_topics

    with Session(engine) as s:
        for k in ("відстрочка по догляду за батьками", "звільнення з військової служби",
                  "розлучення через суд"):  # fmt: skip
            s.add(PlanItem(main_keyword=k, keywords=[k]))
        s.commit()
    topics = other_topics(engine, "звільнення з військової служби",
                          "звільнення з військової служби догляд за батьками рапорт")  # fmt: skip
    assert topics == ["відстрочка по догляду за батьками"]  # itself and unrelated topics left out
    p = build_system_prompt(PromptOptions(
        language="uk", keyword="звільнення", template="", words=900, add_sources=False,
        internal_links=[("[стаття] Як подати рапорт", "https://ex.ua/blog/raport")],
        other_topics=topics,
    ))  # fmt: skip
    assert "## Межі статті (кластер)" in p and "Не дублюй їх" in p
    assert (
        "відстрочка по догляду за батьками" in p
        and "використай найдоречніші):\n- [стаття] Як подати рапорт" in p
    )


def test_semantic_links_by_practice_and_synonyms() -> None:
    pages = [
        SitePage(site="ex.ua", own=True, url="https://ex.ua/posluhy", title="Послуги"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/posluhy/viyskoviy",
                 title="Військовий адвокат"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/posluhy/dtp", title="Адвокат по ДТП"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/cases/viiskovi",
                 title="Успішні військові справи"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/cases/viiskovi/vlk",
                 title="Оскарження рішення ВЛК"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/blog/raport",
                 title="Як подати та підготувати рапорт"),
        SitePage(site="ex.ua", own=True, url="https://ex.ua/blog/alimenty",
                 title="Аліменти на дитину"),
    ]  # fmt: skip
    # «74а» says nothing about ВЛК or the military in words: synonyms + practice area do.
    urls = [m.url for m in sites.link_candidates("оскарження за статтею 74а", pages,
                                                 semantic=False)]  # fmt: skip
    assert urls[0] == "https://ex.ua/posluhy/viyskoviy"
    assert "https://ex.ua/cases/viiskovi/vlk" in urls
    assert "https://ex.ua/cases/viiskovi" in urls  # the practice's cases hub
    # «позбавлення прав за алкоголь» is ДТП, not the military service.
    dtp = sites.link_candidates("позбавлення прав за алкоголь", pages, semantic=False)
    assert dtp[0].url == "https://ex.ua/posluhy/dtp"
    # The рапорт article is offered to the writer for an article about звільнення.
    more = sites.practice_pages("звільнення з військової служби", pages)
    assert "https://ex.ua/blog/raport" in [m.url for m in more]
    assert "https://ex.ua/blog/alimenty" not in [m.url for m in more]
    p = build_system_prompt(PromptOptions(
        language="uk", keyword="звільнення", template="", words=900, add_sources=False,
        internal_links=[("[послуга] Військовий адвокат", "https://ex.ua/posluhy/viyskoviy")],
        site_url="https://ex.ua"))  # fmt: skip
    assert "за змістом, а не за збігом слів" in p and "https://ex.ua/sitemap.xml" in p
    assert "Інші сторінки цієї ж практики" not in p and "до 5 посилань" in p


def test_keys_listed_intro_and_serp_gap() -> None:
    from contentfetch.core.write.prompts import Company, PromptOptions, build_system_prompt

    p = build_system_prompt(
        PromptOptions(language="uk", keyword="оскарження ВЛК", template="", words=1500,
                      add_sources=False, research=True,
                      seo_keys=["оскарження ВЛК", "стаття 74а", "військовий адвокат"],
                      company=Company(about="«Моє Право»", cases="Кейс: зняли непридатність"))
    )  # fmt: skip
    # every extra key is in its own numbered list (the main keyword is not repeated there)
    assert "## Додаткові ключі (2)" in p and "1. стаття 74а\n2. військовий адвокат" in p
    assert "половині H2/H3" in p and "на початку, і в середині, і в кінці" in p
    assert "продуктовий вступ" in p and "наші заслуги" in p
    assert "Проблема клієнта → що ми зробили" in p
    assert "Аналіз видачі і унікальність" in p and "чого людина не знайде в Google" in p
    assert "Люди також питають" in p  # with research, Claude checks the live SERP


def test_meta_tags_without_extra_details() -> None:
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt
    from contentfetch.core.write.seo_check import _META_DETAIL_RE

    p = build_system_prompt(PromptOptions(language="uk", keyword="ВЛК", template="", words=900,
                                          add_sources=False))  # fmt: skip
    assert "судовий збір" in p and "Мета-теги — лише суть сторінки" in p
    bad = "Оскарження ВЛК: судовий збір 1211 грн, строк 10 днів, ст. 74а, від 01.02.2026"
    assert _META_DETAIL_RE.search(bad)
    for found in ("судовий збір", "1211 грн", "10 днів", "ст. 74", "01.02.2026"):
        assert any(found in m for m in _META_DETAIL_RE.findall(bad)), found
    assert not _META_DETAIL_RE.search("Оскарження рішення ВЛК у 2026 році: як діяти — Моє Право")


def test_saved_keywords_closest_first(engine) -> None:  # type: ignore[no-untyped-def]
    from sqlmodel import Session

    from contentfetch.core.keywords import saved_keywords
    from contentfetch.db.models import KeywordResearch

    with Session(engine) as s:
        s.add(KeywordResearch(keywords=[
            {"keyword": "розлучення через суд", "popularity": 90},
            {"keyword": "оскарження влк ціна", "popularity": 20, "difficulty": 24.4,
             "kd_label": "easy"},
            {"keyword": "оскарження влк до суду", "popularity": 100},
        ]))  # fmt: skip
        s.commit()
    out = saved_keywords(engine, "оскарження ВЛК")
    assert [r["keyword"] for r in out][:2] == ["оскарження влк до суду", "оскарження влк ціна"]
    assert out[1]["difficulty"] == 24.4 and out[-1]["keyword"] == "розлучення через суд"


def test_apply_difficulty_results() -> None:
    from contentfetch.core.difficulty import Difficulty, apply_results

    rows = [{"keyword": "a", "popularity": 50}, {"keyword": "b", "popularity": 80}]
    out = apply_results(rows, [Difficulty("a", 40.0, "medium", 0.5, 0.2, 10),
                               Difficulty("b", 0.0, "unknown", 0, 0, 0, error="blocked")])  # fmt: skip
    assert out[0]["difficulty"] == 40.0 and out[0]["opportunity"] == 30.0
    assert "difficulty" not in out[1]  # a failed check leaves the row unchecked


def test_background_difficulty_backs_off_then_saves(engine, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import time

    from sqlmodel import Session

    from contentfetch.core import difficulty as dif
    from contentfetch.db.models import KeywordResearch

    with Session(engine) as s:
        run = KeywordResearch(keywords=[{"keyword": "a", "popularity": 50},
                                        {"keyword": "b", "popularity": 10}])  # fmt: skip
        s.add(run)
        s.commit()
        rid = run.id
    calls = {"n": 0}

    async def fake_check(part, base_url):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 1:  # first try: rate-limited
            return [dif.Difficulty(k, 0, "unknown", 0, 0, 0, error="rate") for k, _ in part]
        return [dif.Difficulty(k, 40.0, "medium", 0.5, 0.2, 10) for k, _ in part]

    monkeypatch.setattr(dif, "check", fake_check)
    assert dif.start_background(engine, rid, [("a", "uk"), ("b", "uk")], "http://x",
                                backoff=(0.01,))  # fmt: skip
    for _ in range(200):
        if not dif.background_status(rid)["running"]:
            break
        time.sleep(0.02)
    st = dif.background_status(rid)
    assert st["done"] == 2 and not st["error"] and calls["n"] == 2
    with Session(engine) as s:
        rows = s.get(KeywordResearch, rid).keywords
    assert [r["difficulty"] for r in rows] == [40.0, 40.0]


def test_brief_analyses_all_found_pages_but_sends_few() -> None:
    from contentfetch.core.write.brief import Source, build_brief, render_brief
    from contentfetch.core.write.prompts import build_user_message

    def src(n: int, heads: list[str]) -> Source:
        return Source(n=n, title=f"T{n}", url=f"https://s{n}.ua/", domain=f"s{n}.ua",
                      site_name=None, language="uk", published=None, word_count=800,
                      markdown=f"текст {n}", text=f"текст {n}",
                      headings=[{"level": 2, "text": h} for h in heads])  # fmt: skip

    serp = [src(i, ["Строки оскарження", "Які документи потрібні"]) for i in range(1, 7)]
    brief = build_brief("оскарження", serp[:2], serp=serp)
    md = render_brief(brief)
    assert "Строки оскарження" in md and brief.serp_pages == 6
    msg = build_user_message(brief)
    assert "<source" not in msg and "текст" not in msg


def test_relevant_cases_per_topic() -> None:
    from contentfetch.core.sites import relevant_cases

    cases = ("Реальні справи компанії, опубліковані на сайті, без персональних даних.\n\n"
             "ВІЙСЬКОВІ СПРАВИ\n\n"
             "1. Оскарження рішення ВЛК. Ми оскаржили висновок ВЛК у суді.\n\n"
             "2. Штраф ТЦК скасовано через суд.\n\n"
             "КРЕДИТИ\n\n"
             "3. Зменшення кредитного боргу через суд, банк погодився.")  # fmt: skip
    vlk = relevant_cases(cases, "оскарження рішення ВЛК")
    assert "1. Оскарження" in vlk and "3. Зменшення" not in vlk and vlk.startswith("Реальні")
    assert "3. Зменшення" in relevant_cases(cases, "борг за кредитом")
    assert relevant_cases(cases, "курси по крипті") == ""


def test_update_mode_prompt_and_message() -> None:
    from contentfetch.core.write.brief import build_brief
    from contentfetch.core.write.prompts import (
        PromptOptions,
        build_system_prompt,
        build_user_message,
    )

    p = build_system_prompt(PromptOptions(language="uk", keyword="ВЛК", template="", words=900,
                                          add_sources=False, update_url="https://ex.ua/vlk"))  # fmt: skip
    assert "## Оновлення нашої статті" in p and "https://ex.ua/vlk" in p
    assert "повну оновлену статтю" in p
    plain = build_system_prompt(PromptOptions(language="uk", keyword="ВЛК", template="", words=900,
                                              add_sources=False))  # fmt: skip
    assert "Оновлення нашої статті" not in plain
    msg = build_user_message(
        build_brief("ВЛК", []), "# Стара стаття\n\nТекст.", "https://ex.ua/vlk"
    )
    assert '<our_article url="https://ex.ua/vlk">' in msg and msg.rstrip().endswith(
        "Онови нашу статтю."
    )
    assert build_user_message(build_brief("ВЛК", [])).rstrip().endswith("Напиши статтю.")


def test_existing_articles_only_articles() -> None:
    from contentfetch.core.sites import existing_articles
    from contentfetch.db.models import SitePage

    pages = [
        SitePage(site="ex.ua", url="https://ex.ua/blog/oskarzhennia-vlk", title="Оскарження рішення ВЛК: інструкція"),
        SitePage(site="ex.ua", url="https://ex.ua/uspishni-spravy/vlk", title="Кейс: оскарження рішення ВЛК"),
        SitePage(site="ex.ua", url="https://ex.ua/ru/uspeshnye-dela/vlk", title="Обжалование решения ВЛК"),
    ]  # fmt: skip
    found = existing_articles("оскарження рішення ВЛК", pages)
    assert [m.url for m in found] == ["https://ex.ua/blog/oskarzhennia-vlk"]


def test_gsc_queries_and_errors(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import httpx
    import pytest

    from contentfetch.core import gsc as g

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/sites"):
            return httpx.Response(200, json={"siteEntry": [{"siteUrl": "sc-domain:ex.ua"}]})
        if "nope" in str(req.url):
            return httpx.Response(403, json={"error": {"message": "denied"}})
        body = __import__("json").loads(req.content)
        if body["dimensions"] == ["query"]:
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "keys": ["влк"],
                            "clicks": 3,
                            "impressions": 120,
                            "ctr": 0.025,
                            "position": 9.44,
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"rows": [
            {"clicks": 7, "impressions": 300, "ctr": 0.023, "position": 11.27}]})  # fmt: skip

    client = httpx.Client(transport=httpx.MockTransport(handler))
    c = g.Gsc("key.json", "sc-domain:ex.ua", client=client)
    c._tok = "t"  # skip signing in
    assert c.sites() == ["sc-domain:ex.ua"]
    assert c.page_queries("https://ex.ua/vlk") == [
        {"query": "влк", "clicks": 3, "impressions": 120, "position": 9.4}
    ]
    from datetime import date, timedelta

    t = g.performance_since(c, "https://ex.ua/vlk", date.today() - timedelta(days=30))
    assert (t.clicks, t.impressions, t.position) == (7, 300, 11.3)
    bad = g.Gsc("key.json", "sc-domain:nope.ua", client=client)
    bad._tok = "t"
    with pytest.raises(g.GscError, match="add the service account"):
        bad.totals(date.today() - timedelta(days=10), date.today())
    with pytest.raises(g.GscError, match="not found"):
        g.Gsc(str(tmp_path / "missing.json"), "sc-domain:ex.ua").sites()
    with pytest.raises(g.GscError, match="isn't connected"):
        g.Gsc("", "sc-domain:ex.ua")


def test_gsc_google_sign_in(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json
    from urllib.parse import parse_qs, urlsplit

    import httpx
    import pytest

    from contentfetch.core import gsc as g

    cf = tmp_path / "client.json"
    cf.write_text(json.dumps({"web": {"client_id": "cid", "client_secret": "sec"}}))
    client = g.read_client(str(cf))
    url = g.sign_in_url(client, "http://localhost:8501/settings", "st8")
    q = parse_qs(urlsplit(url).query)
    assert q["scope"] == [g.SCOPE] and q["access_type"] == ["offline"] and q["state"] == ["st8"]

    def ok(req: httpx.Request) -> httpx.Response:
        assert b"code=abc" in req.content and b"client_secret=sec" in req.content
        return httpx.Response(200, json={"access_token": "a", "refresh_token": "r1"})

    dest = tmp_path / "gsc-token.json"
    g.finish_sign_in(client, "abc", "http://localhost:8501/settings", dest,
                     http=httpx.Client(transport=httpx.MockTransport(ok)))  # fmt: skip
    saved = json.loads(dest.read_text())
    assert saved == {"type": "authorized_user", "client_id": "cid", "client_secret": "sec",
                     "refresh_token": "r1"}  # fmt: skip
    assert oct(dest.stat().st_mode)[-3:] == "600"

    def bad(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Bad code"})

    with pytest.raises(g.GscError, match="Bad code"):
        g.finish_sign_in(client, "x", "http://localhost:8501/settings", dest,
                         http=httpx.Client(transport=httpx.MockTransport(bad)))  # fmt: skip
    (tmp_path / "sa.json").write_text("{}")
    with pytest.raises(g.GscError, match="isn't an OAuth client"):
        g.read_client(str(tmp_path / "sa.json"))


def _row(q: str, page: str, imp: int, pos: float) -> dict:  # type: ignore[type-arg]
    return {"query": q, "page": page, "clicks": 0, "impressions": imp, "position": pos}


def test_gsc_queries_for_topic_and_ranking_page() -> None:
    from contentfetch.core.gsc import prompt_queries, queries_for, ranking_page

    s = "https://ex.ua"
    cities = [_row(f"військовий юрист {c}", f"{s}/lawyers/{c}", 50, 20.0)
              for c in ("rivne", "lutsk", "kyiv", "lviv", "odesa", "uman")]  # fmt: skip
    rows = [
        *cities,
        _row("військовий юрист", f"{s}/services/military", 120, 60.0),
        _row("військовий юрист", f"{s}/", 10, 5.0),
        _row("консультація військового юриста", f"{s}/services/military", 60, 40.0),
        _row("оскарження рішення тцк", f"{s}/tck", 30, 12.0),
        _row("оскарження рішення влк", f"{s}/vlk", 5, 9.0),
    ]  # fmt: skip
    # Two-word topics need both words: «оскарження ВЛК» doesn't take the ТЦК query.
    assert [q["query"] for q in queries_for("оскарження ВЛК", rows)] == ["оскарження рішення влк"]
    agg = {q["query"]: q for q in queries_for("військовий адвокат", rows, limit=50)}
    assert agg["військовий юрист"]["impressions"] == 130
    assert agg["військовий юрист"]["page"] == f"{s}/services/military"
    assert agg["військовий юрист"]["position"] == round((120 * 60 + 10 * 5) / 130, 1)
    # City pages' queries stay out of a general article…
    assert [q["query"] for q in prompt_queries("військовий адвокат", rows)] == [
        "військовий юрист", "консультація військового юриста"]  # fmt: skip
    rp = ranking_page("військовий адвокат", rows, skip=(f"{s}/",))
    assert rp is not None and rp["page"] == f"{s}/services/military" and rp["impressions"] == 190
    assert ranking_page("оскарження ВЛК", rows) is None  # too few impressions to matter


def test_gsc_queries_in_prompt() -> None:
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    o = PromptOptions(language="uk", keyword="військовий адвокат", template="", words=900,
                      add_sources=False, seo_keys=["військовий юрист"],
                      gsc_queries=[("військовий юрист", 130, 55.0),
                                   ("консультація військового юриста", 60, 40.0)])  # fmt: skip
    p = build_system_prompt(o)
    assert "## Як нас уже шукають у Google" in p
    assert "- консультація військового юриста · 60 · 40" in p
    assert "- військовий юрист ·" not in p  # already an SEO key
    o.gsc_queries = []
    assert "Як нас уже шукають" not in build_system_prompt(o)


def test_takeaways_short_with_practice_and_cta():
    from contentfetch.core.write.prompts import Company, PromptOptions, build_system_prompt
    from contentfetch.core.write.seo_check import check_draft as seo_check

    sys_p = build_system_prompt(
        PromptOptions(
            language="uk",
            keyword="ВЛК",
            template="",
            words=900,
            add_sources=False,
            company=Company(about="«Моє Право», адвокати"),
        )
    )
    assert "увесь блок до 80 слів" in sys_p and "наша практика" in sys_p
    assert "діловий заклик" in sys_p
    assert "факти, які відповідають на головні запити людей" in sys_p and "ChatGPT" in sys_p
    plain = build_system_prompt(
        PromptOptions(language="uk", keyword="ВЛК", template="", words=900, add_sources=False)
    )
    assert "увесь блок до 80 слів" in plain and "наша практика" not in plain

    long_md = "# ВЛК\n\n## Коротко про головне\n" + "- " + "слово " * 100 + "\n\n## Далі\nтекст"
    short_md = (
        "# ВЛК\n\n## Коротко про головне\n- Строк 30 днів.\n- Подайте рапорт.\n\n## Далі\nтекст"
    )
    name = "«Коротко про головне» is short (≤ 90 words)"
    assert not {c.name: c for c in seo_check(long_md, "ВЛК")}[name].ok
    assert {c.name: c for c in seo_check(short_md, "ВЛК")}[name].ok


def test_prompt_materials_first_clusters_and_unique_rules():
    from datetime import date as _d

    from contentfetch.core.write.brief import Source, build_brief
    from contentfetch.core.write.prompts import (
        PromptOptions,
        build_chat_prompt,
        build_system_prompt,
        build_user_message,
    )

    sys_p = build_system_prompt(
        PromptOptions(language="uk", keyword="ВЛК", template="", words=900, add_sources=False)
    )
    assert "## Матеріали" in sys_p and "Переказ джерела речення за реченням" in sys_p
    assert "Інформаційний приріст" in sys_p and "перше речення під заголовком" in sys_p
    assert "Перед виведенням подумки перевір" in sys_p
    src = Source(n=1, title="T", url="https://a.ua/x", domain="a.ua", site_name=None,
                 language="uk", published=_d(2026, 3, 1), word_count=120,
                 markdown="## Строки\nТекст.", text="Текст.")  # fmt: skip
    user = build_user_message(build_brief("ВЛК", [src]))
    assert "[1] T — https://a.ua/x, 2026-03-01" in user
    chat = build_chat_prompt(sys_p, user)
    # materials first, then the rules, the task last
    assert chat.index("<brief>") < chat.index("<instructions>") < chat.index("Напиши статтю.")
    assert chat.rstrip().endswith("Напиши статтю.")


def test_prompt_length_is_a_firm_limit():
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    def sp(words: int) -> str:
        return build_system_prompt(
            PromptOptions(language="uk", keyword="ВЛК", template="", words=words, add_sources=False)
        )

    short, long_ = sp(800), sp(2000)
    assert "Обсяг — 800 слів (допустимо 720–880" in short and "обсяг статті 720–880" in short
    assert "3–5 повʼязаних підпитань" in short and "FAQ): 3 питання" in short
    assert "5–8 повʼязаних" in long_ and "FAQ): 3–5 питань" in long_


def test_prompt_key_report_professional_takeaways_and_comparison_table():
    from contentfetch.core.write.drafts import split_key_report
    from contentfetch.core.write.prompts import Company, PromptOptions, build_system_prompt

    o = PromptOptions(language="uk", keyword="оскарження 130 стаття", template="",
                      words=1500, add_sources=False, seo_keys=["штраф 130"],
                      company=Company(about="Юридична компанія «Моє Право»."))  # fmt: skip
    p = build_system_prompt(o)
    assert "## Звіт по ключах" in p and "Прямих | Розбавлених" in p
    assert "професійний" in p and "«Наш кейс:»" in p
    assert "таблиця-порівняння" in p and "Юрист без практики в таких справах" in p
    assert "без порівняння з іншими юристами" not in p
    article, report = split_key_report("# H1\n\nТекст.\n\n---\n\n## Звіт по ключах\n| a | 1 |")
    assert article == "# H1\n\nТекст." and report.startswith("## Звіт по ключах")
    assert split_key_report("# H1\n\nТекст.") == ("# H1\n\nТекст.", "")


def test_prompt_images_with_alt_and_no_dates():
    from contentfetch.config import WriterConfig
    from contentfetch.core.write.drafts import split_key_report, split_title
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    o = PromptOptions(language="uk", keyword="оскарження 130", template="", words=1500,
                      add_sources=False, images=True, image_style="світлий фон, синій акцент")  # fmt: skip
    p = build_system_prompt(o)
    assert "## Зображення (3 штуки, WEBP" in p and "Зображення 1 — шапка" in p
    assert "Alt обов'язковий" in p and "Не використовуй генератор зображень" in p
    assert "композиція щоразу нова" in p and "промпт англійською" not in p
    assert '<svg viewBox="0 0 151 100">' in WriterConfig().image_style  # the real logo
    assert "по одному різному додатковому ключу" not in p  # no extra keys here
    o.seo_keys = ["позбавлення прав", "апеляція 130"]
    assert "по одному різному додатковому ключу слово в слово" in build_system_prompt(o)
    assert "жодних дат" in p and "синій акцент" in p and "## Промпти для зображень" in p
    assert "## Зображення" not in build_system_prompt(PromptOptions(
        language="uk", keyword="x", template="", words=800, add_sources=False))  # fmt: skip
    md = "![Водій біля авто](shapka.webp)\n\n# Заголовок\n\nТекст.\n\n---\n## Промпти для зображень\n1."
    article, extra = split_key_report(md)
    assert extra.startswith("## Промпти") and split_title(article)[0] == "Заголовок"
    assert split_title(article)[1].startswith("![Водій")


def test_prompt_uses_h3_and_h4():
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    def prompt(words: int) -> str:
        return build_system_prompt(PromptOptions(
            language="uk", keyword="x", template="", words=words, add_sources=False))  # fmt: skip

    assert "H4 — лише під H3" in prompt(2000) and "H2–H4 (##, ###, ####)" in prompt(2000)
    assert "Стаття коротка, тож H4" in prompt(700) and "Стаття коротка" not in prompt(2000)


def test_prompt_people_first_and_few_law_references():
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    p = build_system_prompt(PromptOptions(
        language="uk", keyword="x", template="", words=1500, add_sources=False))  # fmt: skip
    assert p.index("Насамперед — для людей") < p.index("## Ключі і семантика")
    assert "до 1 посилання на норму на 150 слів" in p
    for old in ("поруч із твердженням", "з нормою закону", "має реквізити", "норма й орган"):
        assert old not in p


def test_every_key_from_the_field_gets_into_the_prompt():
    from contentfetch.core.write.prompts import (
        PromptOptions,
        build_system_prompt,
        missing_keys,
        parse_keys,
    )
    from contentfetch.core.write.seo_check import key_usage

    text = (
        "1. пʼяне водіння штраф\n- 130 стаття штраф\nоскарження 130 ст\t1200; "
        'позовна заява зразок"\n130 Стаття штраф, 3 група інвалідності\n\n'
    )
    keys = parse_keys(text)
    assert keys == ["пʼяне водіння штраф", "130 стаття штраф", "оскарження 130 ст",
                    "позовна заява зразок", "3 група інвалідності"]  # fmt: skip
    p = build_system_prompt(PromptOptions(language="uk", keyword="оскарження 130 стаття",
                                          template="", words=1500, add_sources=False,
                                          seo_keys=keys))  # fmt: skip
    assert missing_keys(p, "оскарження 130 стаття", keys) == []
    assert missing_keys(p, "інший", [*keys, "загублений ключ"]) == ["інший", "загублений ключ"]

    md = "Оскарження (130 ст.) можливе.\n\nШтраф за водіння. Позовна заява.\n\nЗразок тут."
    use = {r["key"]: (r["exact"], r["diluted"]) for r in key_usage(md, keys)}
    assert use["оскарження 130 ст"] == (1, 0)
    # words scattered over different sentences are not a use of the key
    assert use["позовна заява зразок"] == (0, 0)


def test_every_key_needs_an_exact_match():
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt
    from contentfetch.core.write.seo_check import check_draft

    p = build_system_prompt(PromptOptions(
        language="uk", keyword="x", template="", words=1500, add_sources=False,
        seo_keys=["оскарження 130 стаття"]))  # fmt: skip
    assert "пряме входження обовʼязкове для кожного ключа" in p
    assert "ламає граматику" not in p and "лише розбавлене" not in p

    def ok(md: str) -> bool:
        checks = check_draft(md, "x", seo_keys=["оскарження 130 стаття"])
        return next(c.ok for c in checks if c.name.startswith("Every extra"))

    assert ok("## Оскарження 130 стаття: строки") and not ok("Оскарження за статтею 130 можливе.")


def test_prompt_citable_sentences_laws_practice_and_situations() -> None:
    from contentfetch.core.write.drafts import split_key_report
    from contentfetch.core.write.prompts import Company, PromptOptions, build_system_prompt

    o = PromptOptions(language="uk", keyword="оскарження", template="", words=1800,
                      add_sources=False, company=Company(about="Компанія «Моє Право»"))  # fmt: skip
    p = build_system_prompt(o)
    assert "щоб ШІ міг процитувати його окремо" in p and "Штраф може бути чималим" in p
    assert "## Конкретні ситуації читача" in p and "Починай розділ із відповіді" in p
    assert "https://zakon.rada.gov.ua/laws/show/z1109-08" in p and "reyestr.court.gov.ua" in p
    assert "## Власна практика з цифрами" in p and "Не всі наші справи опубліковані" in p
    assert "Цифри — лише реальні" in p and "## Дані від адвоката" in p
    assert "Чи дотримався я вимог промпту щодо написання фактів" in p  # self-check at the end
    assert p.index("## Останній крок") > p.index("## Перед виведенням подумки перевір")
    bare = build_system_prompt(PromptOptions(language="uk", keyword="x", template="", words=800,
                                             add_sources=False))  # fmt: skip
    assert "Дані від адвоката" not in bare and "Власна практика з цифрами" not in bare
    article, extra = split_key_report("# H1\n\nТекст.\n\n---\n\n## Дані від адвоката\n1. [N]")
    assert article == "# H1\n\nТекст." and "[N]" in extra


def test_prompt_role_is_a_legal_writer_of_the_topic() -> None:
    from contentfetch.core.write.prompts import Company, PromptOptions, build_system_prompt

    def role(keyword: str, about: str = "Компанія «Моє Право»") -> str:
        return build_system_prompt(PromptOptions(
            language="uk", keyword=keyword, template="", words=1200, add_sources=False,
            company=Company(about=about))).split("\n", 1)[0]  # fmt: skip

    army = role("звільнення з військової служби по догляду за дружиною інвалідом")
    assert "юридичний райтер" in army and "військове право" in army
    assert "кредитні спори" in role("борг за кредитом мфо")
    assert "сімейні" in role("розлучення через суд")
    for kw in ("оскарження 130 стаття", "обжалование статьи 130", "адвокат ст. 130"):
        assert "ДТП" in role(kw), kw
    assert "теми, які веде наша компанія" in role("реєстрація тов")
    assert "юридичний райтер" not in role("кава", about="")


def test_prompt_beats_competitors_and_mentions_company_throughout() -> None:
    from contentfetch.core.write.prompts import Company, PromptOptions, build_system_prompt

    def prompt(about: str) -> str:
        return build_system_prompt(PromptOptions(
            language="uk", keyword="оскарження влк", template="", words=1200, add_sources=False,
            company=Company(about=about)))  # fmt: skip

    firm, plain = prompt("Компанія «Моє Право»"), prompt("")
    for p in (firm, plain):
        assert "унікальніша й експертніша за кожну сторінку топу" in p
    assert "Згадки про нас — упродовж усього тексту" in firm
    assert "Заслуги показуй фактами" in firm and "ще двічі" not in firm
    assert "Згадки про нас" not in plain and "компанію згадано" not in plain


def test_prompt_requires_h3_and_unique_advice_with_report() -> None:
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    def prompt(words: int) -> str:
        return build_system_prompt(PromptOptions(
            language="uk", keyword="x", template="", words=words, add_sources=False))  # fmt: skip

    long, short = prompt(1500), prompt(700)
    assert "H3 обовʼязкові — 4–7" in long and "H3 обовʼязкові — 2–4" in short
    assert "встановити факт родинних відносин" in long and "проживання однією сімʼєю" in long
    assert long.index("## Звіт по ключах") < long.index("### Використані поради й приклади")


def test_seo_check_h3_and_bold_lines() -> None:
    def checks(md: str) -> dict:
        return {c.name: c for c in check_draft(md, "влк")}

    fake = checks("# ВЛК\n\n## Розділ\n\n**Що робити, якщо групи немає?**\n\nТекст.")
    assert not fake["No bold lines instead of headings"].ok
    assert not fake["H3 subheadings (2+)"].ok
    good = checks("# ВЛК\n\n## Розділ\n\n### Перше питання?\n\nА.\n\n### Друге?\n\nБ.\n\n"
                  "## Часті питання\n\n**Чи можна оскаржити ВЛК?**\n\nТак.")  # fmt: skip
    assert good["No bold lines instead of headings"].ok and good["H3 subheadings (2+)"].ok


def test_top_length_is_an_average_without_outliers() -> None:
    from contentfetch.core.write.brief import top_length

    assert top_length([1000, 1200, 1400, 9000, 150]) == (
        1200,
        3,
    )  # a law's text and a stub left out
    assert top_length([1000] * 10 + [3000]) == (1000, 10)  # only the first ten count
    assert top_length([]) == (0, 0) and top_length([100]) == (0, 0)


def test_prompt_keys_in_headings_entities_and_length_without_padding() -> None:
    from contentfetch.core.write.prompts import PromptOptions, build_system_prompt

    def prompt(words: int, keys: list[str], top: tuple[int, int] = (0, 0)) -> str:
        return build_system_prompt(PromptOptions(
            language="uk", keyword="оскарження влк", template="", words=words, add_sources=False,
            seo_keys=keys, top_length=top))  # fmt: skip

    p = prompt(1500, ["скарга на влк", "повторна влк"], (1480, 9))
    assert "Ключі в заголовках H2–H4" in p and "Поєднуй ключі із сутностями" in p
    assert "Кожен ключ — 2–4 рази" in p and "розбавлені" in p
    assert "Середній обсяг статей у топі за цим запитом — близько 1480 слів" in p
    assert "не дописуй заради обсягу" in p and "Вода — це речення" in p
    assert "розкрий кроки, приклади й нюанси" not in p  # it invited padding
    assert "Ключів багато для цього обсягу" in prompt(800, [f"ключ {i}" for i in range(10)])
    assert "Середній обсяг статей у топі" not in prompt(1500, [])


def test_seo_check_keys_in_headings_and_repeated() -> None:
    def checks(md: str) -> dict:
        return {c.name: c for c in check_draft(md, "оскарження влк", seo_keys=["повторна влк"])}

    filler = "Комісія розглядає документи заявника. " * 40
    good = checks(f"# Оскарження ВЛК\n\n## Повторна ВЛК: коли призначають?\n\n{filler}\n\n"
                  "## Скільки чекати?\n\nПовторну ВЛК призначає комісія.")  # fmt: skip
    assert good["Keys in H2–H4 (40%+)"].ok and good["Extra SEO keys used 2+ times"].ok
    bad = checks(f"# Оскарження ВЛК\n\n## Строки\n\n{filler}\n\n## Документи\n\nТекст.")
    assert not bad["Keys in H2–H4 (40%+)"].ok and not bad["Extra SEO keys used 2+ times"].ok
