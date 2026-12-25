"""The search pipeline: discovery → fetch & extract → rank → save.

Each stage reads its inputs from and writes its results to the DB, so stages can be
re-run individually and an interrupted job resumes where it stopped.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, delete, select

from contentfetch.config import MAX_MIN_WORDS, AppConfig, Secrets
from contentfetch.core.discovery import (
    custom_query_plan,
    discover,
    is_ukrainian_site,
    plan_queries,
    russian_page_reason,
    ukrainian_page_reason,
)
from contentfetch.core.extract.checks import (
    challenge_reason,
    date_reason,
    has_paywall_marker,
    language_reason,
    listing_reason,
)
from contentfetch.core.extract.dedupe import find_near_duplicates, from_hex, simhash, to_hex
from contentfetch.core.extract.extractor import (
    Extracted,
    count_words,
    decode_html,
    detect_language,
    extract_article,
)
from contentfetch.core.fetch.cache import PageCacheStore
from contentfetch.core.fetch.fetcher import Fetcher, FetchResult
from contentfetch.core.rank.specific import precision_queries
from contentfetch.core.search import SearchError, make_adapter
from contentfetch.core.urls import domain_of, normalize_url
from contentfetch.db.models import (
    Article,
    Candidate,
    CandidateStatus,
    SavedFile,
    Search,
    SearchStatus,
    accepted_languages,
)

log = logging.getLogger(__name__)

StopCheck = Callable[[], bool]


class StopRequested(Exception):
    """Raised when a job is paused/cancelled between work items."""


def _never() -> bool:
    return False


# --------------------------------------------------------------------------- helpers


def create_search(engine: Engine, **fields: Any) -> Search:
    """Insert a new search (fields = ``Search`` columns) and return it."""
    with Session(engine, expire_on_commit=False) as s:
        search = Search(**fields)
        s.add(search)
        s.commit()
        s.refresh(search)
        return search


def get_search(engine: Engine, search_id: int) -> Search:
    with Session(engine, expire_on_commit=False) as s:
        search = s.get(Search, search_id)
        if search is None:
            raise ValueError(f"search {search_id} not found")
        return search


def set_status(engine: Engine, search_id: int, status: str, error: str | None = None) -> None:
    with Session(engine) as s:
        search = s.get(Search, search_id)
        if search is None:
            return
        search.status = status
        search.error = error
        if status in (SearchStatus.DONE, SearchStatus.READY, SearchStatus.FAILED):
            search.finished_at = datetime.now(UTC)
        s.add(search)
        s.commit()


def _bump(engine: Engine, search_id: int, **deltas: int) -> None:
    """Atomically increment progress counters (``n_found``, ``n_skipped``...)."""
    sets = ", ".join(f"{k} = {k} + :{k}" for k in deltas)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE search SET {sets} WHERE id = :id"), {**deltas, "id": search_id})


def _skip(engine: Engine, cand_id: int, stage: str, reason: str) -> None:
    with Session(engine) as s:
        c = s.get(Candidate, cand_id)
        if c is None:
            return
        c.status = CandidateStatus.SKIPPED
        c.skip_stage = stage
        c.skip_reason = reason
        s.add(c)
        s.commit()
        _bump(engine, c.search_id, n_skipped=1)


def recount(engine: Engine, search_id: int) -> None:
    """Recompute all counters from the DB (after re-runs)."""
    with Session(engine) as s:
        search = s.get(Search, search_id)
        if search is None:
            return
        cands = s.exec(select(Candidate).where(Candidate.search_id == search_id)).all()
        arts = s.exec(select(Article).where(Article.search_id == search_id)).all()
        search.n_found = len(cands)
        search.n_skipped = sum(c.status == CandidateStatus.SKIPPED for c in cands)
        search.n_extracted = sum(a.duplicate_of is None for a in arts)
        search.n_fetched = search.n_extracted + sum(
            c.status == CandidateStatus.SKIPPED and c.skip_stage == "extract" for c in cands
        )
        search.n_saved = sum(a.saved for a in arts)
        s.add(search)
        s.commit()


# --------------------------------------------------------------------------- 1. discovery


async def discovery_stage(
    engine: Engine,
    search_id: int,
    cfg: AppConfig,
    secrets: Secrets,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Generate queries, search, and store candidates. Re-running replaces previous results."""
    search = get_search(engine, search_id)
    set_status(engine, search_id, SearchStatus.DISCOVERING)
    with Session(engine) as s:
        art_ids = [a.id for a in s.exec(select(Article).where(Article.search_id == search_id))]
        if art_ids:
            s.exec(delete(SavedFile).where(col(SavedFile.article_id).in_(art_ids)))
        s.exec(delete(Article).where(col(Article.search_id) == search_id))
        s.exec(delete(Candidate).where(col(Candidate.search_id) == search_id))
        s.commit()

    adapter = make_adapter(search.provider, cfg, secrets)
    langs = accepted_languages(search)
    # The user's own queries go first (sent as written); then the automatic variants.
    custom = custom_query_plan(search.custom_queries or [], langs, list(cfg.languages))
    generated: list[tuple[str, str]] = []
    if search.primary_keyword.strip() and not (search.only_custom_queries and custom):
        generated = plan_queries(
            search.primary_keyword,
            search.secondary_keywords,
            langs,
            search.keyword_variants or {},
            cfg.query_templates,
            search.include_domains,
            cfg.search.max_queries,
        )
    # Extra queries aimed at specific terms ("74а", "№402") in the keyword and own queries:
    # without them, engines return general pages on the topic.
    precise: list[tuple[str, str]] = []
    for text_, lang in [(search.primary_keyword, langs[0]), *custom]:
        precise += [(q, lang) for q in precision_queries(text_, lang)]
    queries = list(dict.fromkeys([*custom, *precise, *generated]))
    blocked = list(dict.fromkeys([*search.blocked_domains, *cfg.rank.blocked_domains]))
    own_client = client is None
    client = client or httpx.AsyncClient()
    try:
        outcome = await discover(
            adapter,
            client,
            queries,
            language=langs[0],
            region=search.region,
            date_filter=search.date_filter,
            results_per_query=cfg.search.results_per_query,
            max_pages=cfg.search.max_pages_per_query,
            limit=search.max_articles * cfg.search.candidate_multiplier,
            include_domains=search.include_domains,
            blocked_domains=blocked,
            enable_pdf=cfg.fetch.enable_pdf,
            non_article_domains=cfg.search.non_article_domains,
            blocked_tlds=cfg.search.blocked_tlds,
            ukrainian_only=search.ukrainian_only,
            ukrainian_domains=cfg.search.ukrainian_domains,
            accepted_languages=langs,
            language_sections=cfg.search.language_sections,
        )
    finally:
        if own_client:
            await client.aclose()

    if not outcome.candidates and not outcome.skipped and outcome.errors:
        # Every query came back empty and at least one engine was refusing: report it
        # instead of finishing as an empty search.
        raise SearchError("No results. " + outcome.errors[0].split(": ", 1)[-1])

    with Session(engine) as s:
        for r in outcome.candidates:
            s.add(
                Candidate(
                    search_id=search_id,
                    url=r.url,
                    normalized_url=normalize_url(r.url),
                    title=r.title,
                    snippet=r.snippet,
                    source_query=r.query,
                    position=r.position,
                )
            )
        for r, reason in outcome.skipped:
            s.add(
                Candidate(
                    search_id=search_id,
                    url=r.url,
                    normalized_url=normalize_url(r.url),
                    title=r.title,
                    snippet=r.snippet,
                    source_query=r.query,
                    position=r.position,
                    status=CandidateStatus.SKIPPED,
                    skip_stage="discovery",
                    skip_reason=reason,
                )
            )
        row = s.get(Search, search_id)
        assert row is not None
        row.queries = outcome.queries
        row.stats = {
            **(row.stats or {}),
            "raw_results": outcome.raw_count,
            "duplicate_urls_merged": outcome.duplicate_count,
            "search_errors": outcome.errors,
            "provider": adapter.name,
        }
        row.n_found = len(outcome.candidates) + len(outcome.skipped)
        row.n_skipped = len(outcome.skipped)
        row.n_fetched = row.n_extracted = row.n_saved = 0
        row.status = SearchStatus.FETCHING
        s.add(row)
        s.commit()
    log.info(
        "discovery done",
        extra={
            "search_id": search_id,
            "candidates": len(outcome.candidates),
            "queries": len(queries),
        },
    )


# --------------------------------------------------------------------------- 2. fetch & extract


def _article_from_pdf(result: FetchResult) -> Extracted | str:
    from contentfetch.core.extract.pdf import extract_pdf, pdf_available

    if not pdf_available():
        return "PDF support not installed (uv sync --extra pdf)"
    try:
        title, body, author, created = extract_pdf(result.body)
    except ValueError as e:
        return str(e)
    lang, _ = detect_language(body)
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    return Extracted(
        title=title,
        text=body,
        markdown="\n\n".join(paragraphs),
        html="".join(f"<p>{p}</p>" for p in paragraphs),
        author=author,
        published=created,
        language=lang,
        word_count=count_words(body),
        extractor="pdf",
    )


async def _render_js(url: str, cfg: AppConfig) -> str | None:
    from contentfetch.core.fetch.browser import render_page

    return await render_page(url, cfg.fetch)


async def _process_candidate(
    engine: Engine,
    search: Search,
    cand: Candidate,
    fetcher: Fetcher,
    cfg: AppConfig,
    write_lock: asyncio.Lock,
) -> None:
    assert cand.id is not None and search.id is not None
    # A short page often answers best: a high limit once dropped 45 good pages of 51.
    min_words = min(search.min_words, MAX_MIN_WORDS)
    result = await fetcher.fetch(cand.url)
    if not result.ok:
        _skip(engine, cand.id, "fetch", result.skip_reason or "fetch failed")
        return
    _bump(engine, search.id, n_fetched=1)

    page_html = ""
    if result.is_pdf:
        ex_or_reason = await asyncio.to_thread(_article_from_pdf, result)
        if isinstance(ex_or_reason, str):
            _skip(engine, cand.id, "extract", ex_or_reason)
            return
        ex: Extracted | None = ex_or_reason
    else:
        page_html = decode_html(result.body)
        reason = challenge_reason(page_html)
        if reason:
            _skip(engine, cand.id, "extract", reason)
            return
        ex = await asyncio.to_thread(extract_article, page_html, result.final_url)
        too_thin = ex is None or ex.word_count < max(min_words, 50)
        if too_thin and cfg.fetch.use_playwright:
            rendered = await _render_js(result.final_url, cfg)
            if rendered:
                ex2 = await asyncio.to_thread(extract_article, rendered, result.final_url)
                if ex2 and (ex is None or ex2.word_count > ex.word_count):
                    ex, page_html = ex2, rendered
                    ex.extractor += "+playwright"

    if ex is None or ex.word_count == 0:
        _skip(engine, cand.id, "extract", "no main article content found")
        return
    if cfg.extract.skip_listing_pages and not result.is_pdf:
        reason = listing_reason(result.final_url, ex.markdown, ex.word_count, page_html, ex.text)
        if reason:
            _skip(engine, cand.id, "extract", reason)
            return
    if ex.word_count < min_words:
        if page_html and has_paywall_marker(page_html):
            _skip(engine, cand.id, "extract", "paywalled (only a teaser is public); not bypassed")
        else:
            _skip(
                engine,
                cand.id,
                "extract",
                f"too short ({ex.word_count} words < {min_words})",
            )
        return
    reason = language_reason(ex.language, accepted_languages(search))
    if reason:
        _skip(engine, cand.id, "extract", reason)
        return
    reason = date_reason(ex.published, ex.updated, search.date_filter)
    if reason:
        _skip(engine, cand.id, "extract", reason)
        return
    if search.ukrainian_only and not search.include_domains:
        reason = russian_page_reason(result.final_url, f"{ex.title}\n{ex.text}")
        if reason:
            _skip(engine, cand.id, "extract", reason)
            return
    if (
        search.ukrainian_only
        and not search.include_domains
        and not is_ukrainian_site(result.final_url, cfg.search.ukrainian_domains)
    ):
        # .com/.pro/.org… sites were let through discovery; keep them only if the page
        # itself is clearly Ukrainian.
        reason = ukrainian_page_reason(ex.language, page_html, ex.text)
        if reason:
            _skip(engine, cand.id, "extract", reason)
            return

    canonical_key = normalize_url(ex.canonical_url or result.final_url)
    async with write_lock:  # canonical-dup check + insert must be atomic across tasks
        with Session(engine) as s:
            existing = s.exec(select(Article).where(Article.search_id == search.id)).all()
            dup = next(
                (
                    a
                    for a in existing
                    if normalize_url(a.canonical_url or a.final_url) == canonical_key
                ),
                None,
            )
            if dup is not None:
                _skip(
                    engine,
                    cand.id,
                    "extract",
                    f"duplicate of article #{dup.id} (same canonical URL)",
                )
                return
            s.add(
                Article(
                    search_id=search.id,
                    candidate_id=cand.id,
                    url=cand.url,
                    final_url=result.final_url,
                    canonical_url=ex.canonical_url,
                    title=ex.title or cand.title or result.final_url,
                    author=ex.author,
                    published=ex.published,
                    updated=ex.updated,
                    site_name=ex.site_name,
                    domain=domain_of(result.final_url),
                    language=ex.language,
                    text=ex.text,
                    markdown=ex.markdown,
                    html=ex.html,
                    headings=ex.headings,
                    alternates=ex.alternates,
                    links=ex.links,
                    image_url=ex.image_url,
                    word_count=ex.word_count,
                    simhash=to_hex(simhash(ex.text)),
                    extractor=ex.extractor,
                )
            )
            c = s.get(Candidate, cand.id)
            assert c is not None
            c.status = CandidateStatus.EXTRACTED
            s.add(c)
            s.commit()
    _bump(engine, search.id, n_extracted=1)


def near_duplicate_pass(engine: Engine, search_id: int, max_distance: int) -> int:
    """Mark near-duplicate articles (keeps the longest). Returns how many were marked."""
    with Session(engine) as s:
        arts = s.exec(
            select(Article).where(
                Article.search_id == search_id, col(Article.duplicate_of).is_(None)
            )
        ).all()
        dupes = find_near_duplicates(
            [
                (a.id, from_hex(a.simhash), a.word_count)
                for a in arts
                if a.id is not None and a.simhash
            ],
            max_distance,
        )
        by_id = {a.id: a for a in arts}
        for dup_id, kept_id in dupes.items():
            a = by_id[dup_id]
            a.duplicate_of = kept_id
            a.selected = False
            s.add(a)
            c = s.get(Candidate, a.candidate_id)
            if c is not None:
                c.status = CandidateStatus.SKIPPED
                c.skip_stage = "dedupe"
                c.skip_reason = f"near-duplicate of article #{kept_id} ({by_id[kept_id].final_url})"
                s.add(c)
        s.commit()
    if dupes:
        recount(engine, search_id)
    return len(dupes)


def translation_pass(engine: Engine, search_id: int, languages: list[str]) -> int:
    """Same article in two languages on one site (hreflang): keep the preferred language.

    Preference follows the search's language order (first = primary); ties keep the longer.
    Returns how many translations were set aside.
    """
    rank_of = {lang: i for i, lang in enumerate(languages)}
    with Session(engine) as s:
        arts = [
            a
            for a in s.exec(
                select(Article).where(
                    Article.search_id == search_id, col(Article.duplicate_of).is_(None)
                )
            ).all()
            if a.id is not None
        ]
        by_url: dict[str, Article] = {}
        for a in arts:
            for u in (a.url, a.final_url, a.canonical_url):
                if u:
                    by_url[normalize_url(u)] = a
        removed: set[int] = set()
        n = 0
        for a in arts:
            if a.id in removed:
                continue
            for alt in a.alternates or []:
                b = by_url.get(normalize_url(alt.get("url", "")))
                if b is None or b.id == a.id or b.id in removed or a.language == b.language:
                    continue

                def pref(x: Article) -> tuple[int, int]:
                    return (rank_of.get(x.language or "", 99), -x.word_count)

                keep, drop = (a, b) if pref(a) <= pref(b) else (b, a)
                assert drop.id is not None
                drop.duplicate_of = keep.id
                drop.translation_of = keep.id
                drop.selected = False
                s.add(drop)
                c = s.get(Candidate, drop.candidate_id)
                if c is not None:
                    c.status = CandidateStatus.SKIPPED
                    c.skip_stage = "dedupe"
                    c.skip_reason = (
                        f"{drop.language} version of article #{keep.id} "
                        f"({keep.language} version kept)"
                    )
                    s.add(c)
                removed.add(drop.id)
                n += 1
                if drop is a:
                    break
        s.commit()
    if n:
        recount(engine, search_id)
    return n


async def fetch_stage(
    engine: Engine,
    search_id: int,
    cfg: AppConfig,
    should_stop: StopCheck = _never,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Fetch and extract every NEW candidate. Already-processed candidates are left alone."""
    search = get_search(engine, search_id)
    set_status(engine, search_id, SearchStatus.FETCHING)
    with Session(engine) as s:
        todo = s.exec(
            select(Candidate)
            .where(Candidate.search_id == search_id, Candidate.status == CandidateStatus.NEW)
            .order_by(col(Candidate.position), col(Candidate.id))
        ).all()

    cache = PageCacheStore(engine, cfg.fetch.cache_days)
    write_lock = asyncio.Lock()
    stopped = False

    async with Fetcher(cfg.fetch, cache, client) as fetcher:
        slots = asyncio.Semaphore(cfg.fetch.concurrency)

        async def worker(c: Candidate) -> None:
            nonlocal stopped
            async with slots:  # check for pause/cancel just before each page
                if stopped or should_stop():
                    stopped = True
                    return
                try:
                    await _process_candidate(engine, search, c, fetcher, cfg, write_lock)
                except Exception as e:  # one bad page must never stop the job
                    log.exception("candidate failed", extra={"url": c.url})
                    assert c.id is not None
                    _skip(engine, c.id, "extract", f"unexpected error ({type(e).__name__})")

        await asyncio.gather(*(worker(c) for c in todo))

    if stopped:
        raise StopRequested()
    near_duplicate_pass(engine, search_id, cfg.extract.near_duplicate_distance)
    if not cfg.extract.keep_translations:
        translation_pass(engine, search_id, accepted_languages(search))
    recount(engine, search_id)


# --------------------------------------------------------------------------- 3. rank


def rank_stage(engine: Engine, search_id: int, cfg: AppConfig) -> None:
    """Score all non-duplicate articles; pre-select the top ``max_articles``."""
    from contentfetch.core.rank.scoring import Doc, score_documents

    search = get_search(engine, search_id)
    set_status(engine, search_id, SearchStatus.RANKING)
    primary_group = [k for k in [search.primary_keyword, *search.secondary_keywords] if k.strip()]
    groups = [primary_group] + [
        [v]
        for lang, v in (search.keyword_variants or {}).items()
        if v.strip() and lang in accepted_languages(search)
    ]
    # Each of the user's own queries is also a way of saying what's relevant.
    groups += [
        [q]
        for q, _ in custom_query_plan(
            search.custom_queries or [], accepted_languages(search), list(cfg.languages)
        )
    ]
    groups = [g for g in groups if g]
    keywords = [k for g in groups for k in g]
    with Session(engine) as s:
        arts = s.exec(
            select(Article).where(
                Article.search_id == search_id, col(Article.duplicate_of).is_(None)
            )
        ).all()
        docs = [
            Doc(
                id=a.id,
                title=a.title,
                text=a.text,
                headings=[str(h.get("text", "")) for h in a.headings],
                word_count=a.word_count,
                published=a.published,
                updated=a.updated,
                author=a.author,
                site_name=a.site_name,
                domain=a.domain,
            )
            for a in arts
            if a.id is not None
        ]
        scored = sorted(
            score_documents(
                docs, keywords, cfg.rank, keyword_groups=groups,
                ukrainian_domains=cfg.search.ukrainian_domains,
            ),
            key=lambda x: -x.score,
        )  # fmt: skip
        by_id = {a.id: a for a in arts}
        for pos, sc in enumerate(scored, start=1):
            a = by_id[sc.id]
            a.score = sc.score
            a.score_parts = sc.parts
            a.keywords_matched = sc.keywords_matched
            a.rank = pos
            if not a.saved:
                a.selected = pos <= search.max_articles
            s.add(a)
        row = s.get(Search, search_id)
        assert row is not None
        row.stats = {
            **(row.stats or {}),
            "semantic_ranking": bool(scored)
            and any(sc.parts.get("semantic", 0) > 0 for sc in scored),
        }
        s.add(row)
        s.commit()
    set_status(engine, search_id, SearchStatus.READY)


# --------------------------------------------------------------------------- 4. save


def save_stage(
    engine: Engine,
    search_id: int,
    cfg: AppConfig,
    article_ids: list[int] | None = None,
) -> None:
    """Write the selected (or given) articles to files and mark the search done."""
    from contentfetch.core.save.saver import save_articles

    set_status(engine, search_id, SearchStatus.SAVING)
    save_articles(engine, search_id, cfg, article_ids)
    set_status(engine, search_id, SearchStatus.DONE)
