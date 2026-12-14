"""Writing without the UI (content plan jobs): prompt from defaults → Claude → saved draft."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig
from contentfetch.core.sites import (
    KIND_LABEL,
    _topic_stems,
    link_candidates,
    page_kind,
    practice_pages,
    relevant_cases,
    site_pages,
)
from contentfetch.core.write.brief import Brief, build_brief
from contentfetch.core.write.claude import ArticleStream, WriterError, WriteResult, make_client
from contentfetch.core.write.drafts import article_sources, save_draft
from contentfetch.core.write.prompts import (
    Company,
    PromptOptions,
    build_system_prompt,
    build_user_message,
)
from contentfetch.db.models import Article, Draft, Search

log = logging.getLogger(__name__)


def internal_links(
    engine: Engine, cfg: AppConfig, text: str, limit: int = 10
) -> list[tuple[str, str]]:
    """(«[type] title», url) of our pages to link from an article about ``text``.

    Types: [послуга] service page, [кейс] case, [стаття] other article/page — read from the
    sitemap index (refresh it with ``sync_site`` first).
    """
    if not cfg.site.url:
        return []
    pages = site_pages(engine, own=True)
    return [(f"[{KIND_LABEL[page_kind(m.url)]}] {m.title}", m.url)
            for m in link_candidates(text, pages, limit)]  # fmt: skip


def more_links(
    engine: Engine, cfg: AppConfig, text: str, exclude: list[tuple[str, str]], limit: int = 25
) -> list[tuple[str, str]]:
    """Other articles and cases of the same practice from the sitemap, for the writer to pick
    the ones related by meaning (not pre-selected by words)."""
    if not cfg.site.url:
        return []
    pages = site_pages(engine, own=True)
    skip = {u for _, u in exclude}
    return [(f"[{KIND_LABEL[page_kind(m.url)]}] {m.title}", m.url)
            for m in practice_pages(text, pages, skip, limit)]  # fmt: skip


def other_topics(engine: Engine, keyword: str, text: str, limit: int = 6) -> list[str]:
    """Our planned / drafted articles on neighbouring topics (separate clusters, no URL yet)."""
    from contentfetch.db.models import PlanItem

    words = _topic_stems(text)
    kw = keyword.strip().lower()
    with Session(engine) as s:
        names = [i.main_keyword for i in s.exec(select(PlanItem)).all()]
        names += [d.keyword for d in s.exec(select(Draft)).all()]
    seen: set[str] = set()
    scored: list[tuple[int, str]] = []
    for n in names:
        key = n.strip().lower()
        if not key or key == kw or key in seen:
            continue
        seen.add(key)
        common = len(words & _topic_stems(n))
        if common >= 1:
            scored.append((common, n.strip()))
    scored.sort(key=lambda x: -x[0])
    return [n for _, n in scored[:limit]]


def best_sources(engine: Engine, search_id: int, n: int = 5, min_score: float = 30) -> list[int]:
    with Session(engine) as s:
        arts = s.exec(
            select(Article)
            .where(Article.search_id == search_id, col(Article.duplicate_of).is_(None))
            .order_by(col(Article.rank))
        ).all()
    good = [a.id for a in arts if a.id is not None and a.score >= min_score]
    return (good or [a.id for a in arts if a.id is not None])[:n]


NO_MATCHING_CASES = (
    "Кейсів саме на цю тему в нашому списку немає. Якщо серед внутрішніх посилань є [кейс] на "
    "цю або суміжну тему — згадай його з посиланням, описуючи лише те, що видно з його назви."
)


def cases_for(cases: str, keyword: str, seo_keys: list[str]) -> str:
    """Only our cases that fit the topic (the full list is long and mostly off-topic)."""
    if not cases.strip():
        return ""
    return relevant_cases(cases, " ".join([keyword, *seo_keys])) or NO_MATCHING_CASES


def options_for(
    engine: Engine,
    cfg: AppConfig,
    brief: Brief,
    keyword: str,
    language: str,
    seo_keys: list[str],
    template_name: str | None = None,
    research: bool | None = None,
) -> PromptOptions:
    wr = cfg.writer
    tpl = next((t for t in wr.templates if t.name == template_name), None) or (
        wr.templates[0] if wr.templates else None
    )
    outline = " ".join(i.heading for i in brief.outline[:10]) + " " + " ".join(brief.lsi_phrases)
    return PromptOptions(
        language=language,
        keyword=keyword,
        template=tpl.instructions if tpl else "",
        words=brief.target_words,
        add_sources=False,
        research=wr.research if research is None else research,
        max_searches=wr.max_searches,
        seo_keys=seo_keys,
        lsi=brief.lsi_phrases,
        internal_links=(links := internal_links(engine, cfg, f"{keyword} {outline}")),
        more_links=more_links(engine, cfg, f"{keyword} {outline}", links),
        site_url=cfg.site.url,
        other_topics=other_topics(engine, keyword, f"{keyword} {outline}"),
        company=Company(
            about=wr.company_about,
            strengths=wr.strengths,
            author=wr.author,
            cases=cases_for(wr.cases, keyword, seo_keys),
            style_sample=wr.style_sample,
        ),
        meta=wr.meta,
        faq=wr.faq,
        examples=wr.examples,
        ai_search=wr.ai_search,
    )


def write_draft(
    engine: Engine,
    cfg: AppConfig,
    api_key: str,
    search: Search,
    source_ids: list[int],
    keyword: str,
    language: str,
    seo_keys: list[str],
    *,
    plan_item_id: int | None = None,
    template_name: str | None = None,
    on_text: Callable[[str], Any] | None = None,
) -> tuple[Draft, WriteResult]:
    """Write and save a draft from ``source_ids``; raises ``WriterError`` on API problems."""
    sources = article_sources(engine, source_ids)
    if not sources:
        raise WriterError("No sources to write from.")
    with Session(engine) as s:
        all_ids = [
            a.id
            for a in s.exec(
                select(Article)
                .where(Article.search_id == search.id, col(Article.duplicate_of).is_(None))
                .order_by(col(Article.rank))
            ).all()
            if a.id is not None
        ]
    serp = article_sources(engine, all_ids)
    by_url = {x.url: x for x in serp}
    brief = build_brief(keyword, [by_url.get(x.url, x) for x in sources], serp=serp or None)
    opts = options_for(engine, cfg, brief, keyword, language, seo_keys, template_name)
    stream = ArticleStream(
        make_client(api_key), model=cfg.writer.model, effort=cfg.writer.effort,
        max_tokens=cfg.writer.max_tokens, system=build_system_prompt(opts),
        user=build_user_message(brief, cfg.writer.max_words_per_source),
        research=opts.research, max_searches=opts.max_searches,
    )  # fmt: skip
    for chunk in stream:
        if on_text:
            on_text(chunk)
    result = stream.result
    if result is None or not result.text:
        raise WriterError("Claude returned no text.")
    tpl = template_name or (cfg.writer.templates[0].name if cfg.writer.templates else "")
    draft = save_draft(
        engine, cfg, search,
        Draft(
            search_id=search.id or 0, keyword=keyword, language=language, template=tpl,
            model=result.model, source_ids=source_ids, markdown=result.text,
            input_tokens=result.input_tokens, output_tokens=result.output_tokens,
            cost_usd=result.cost_usd, searches=result.searches,
            search_queries=result.search_queries, found_pages=result.found_pages,
            seo_keys=seo_keys, lsi=brief.lsi_phrases, plan_item_id=plan_item_id,
        ),
        sources,
    )  # fmt: skip
    return draft, result


async def read_our_page(cfg: AppConfig, url: str) -> tuple[str, str]:
    """(title, Markdown text) of our published page, read now (no cache); ("", "") if unreadable."""
    from contentfetch.core.extract.extractor import decode_html, extract_article
    from contentfetch.core.fetch.fetcher import Fetcher

    async with Fetcher(cfg.fetch) as f:
        r = await f.fetch(url)
    if not r.ok or r.is_pdf:
        return "", ""
    ex = extract_article(decode_html(r.body), r.final_url or url)
    return (ex.title, ex.markdown) if ex else ("", "")
