"""SQLModel tables: searches, candidates (discovered URLs), articles, files, cache, jobs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Column, LargeBinary, Text
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class SearchStatus(StrEnum):
    QUEUED = "queued"
    DISCOVERING = "discovering"
    FETCHING = "fetching"
    RANKING = "ranking"
    READY = "ready"  # ranked, waiting for the user to pick articles
    SAVING = "saving"
    DONE = "done"
    FAILED = "failed"


class CandidateStatus(StrEnum):
    NEW = "new"
    EXTRACTED = "extracted"
    SKIPPED = "skipped"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobKind(StrEnum):
    SEARCH = "search"  # discovery -> fetch/extract -> rank (-> save if auto_save)
    SAVE = "save"  # save selected articles
    RERUN = "rerun"  # re-run a single stage (payload["stage"])
    PLAN = "plan"  # content plan item: search → write a draft (payload["plan_item_id"])


class Batch(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    created_at: datetime = Field(default_factory=utcnow)


class Search(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    primary_keyword: str
    secondary_keywords: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    language: str = "uk"  # primary language (its version wins over translations)
    # Accepted article languages; empty in old rows means [language].
    languages: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # The keyword written in other languages, e.g. {"ru": "как заварить кофе"} (no auto-translation).
    keyword_variants: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    ukrainian_only: bool = False
    # Write page: the last used {"keyword", "seo"} fields, so they survive a page reload.
    write_keys: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    # Whole search queries written by the user, sent as-is ("ru: ..." forces a language).
    custom_queries: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    only_custom_queries: bool = False  # True: don't add automatic keyword/template queries
    region: str = ""
    max_articles: int = 20
    date_filter: str = "any"
    min_words: int = 300
    include_domains: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    blocked_domains: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    formats: list[str] = Field(default_factory=lambda: ["md"], sa_column=Column(JSON))
    output_dir: str = ""
    auto_save: bool = False
    provider: str = "searxng"
    batch_id: int | None = Field(default=None, foreign_key="batch.id", index=True)

    status: str = Field(default=SearchStatus.QUEUED, index=True)
    error: str | None = None
    folder_path: str | None = None
    queries: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # Discovery/fetch statistics for search_report.md (raw results, duplicates, errors...).
    stats: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    # Live counters for the progress view.
    n_found: int = 0
    n_fetched: int = 0
    n_extracted: int = 0
    n_skipped: int = 0
    n_saved: int = 0
    finished_at: datetime | None = None


def accepted_languages(search: Search) -> list[str]:
    """The article languages a search accepts (old rows only have ``language``)."""
    return list(search.languages or [search.language])


class Candidate(SQLModel, table=True):
    """A URL found during discovery. Every candidate ends EXTRACTED or SKIPPED (with reason)."""

    id: int | None = Field(default=None, primary_key=True)
    search_id: int = Field(foreign_key="search.id", index=True)
    url: str
    normalized_url: str = Field(index=True)
    title: str = ""
    snippet: str = ""
    source_query: str = ""
    position: int = 0
    status: str = Field(default=CandidateStatus.NEW, index=True)
    skip_stage: str | None = None
    skip_reason: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Article(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    search_id: int = Field(foreign_key="search.id", index=True)
    candidate_id: int = Field(foreign_key="candidate.id", index=True)
    url: str
    final_url: str
    canonical_url: str | None = None
    title: str = ""
    author: str | None = None
    published: date | None = None
    updated: date | None = None
    site_name: str | None = None
    domain: str = Field(default="", index=True)
    language: str | None = None
    text: str = Field(default="", sa_column=Column(Text))
    markdown: str = Field(default="", sa_column=Column(Text))
    html: str = Field(default="", sa_column=Column(Text))
    headings: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    links: list[dict[str, str]] = Field(default_factory=list, sa_column=Column(JSON))
    image_url: str | None = None
    # hreflang alternates: [{"lang": "ru", "url": "..."}] (same article in other languages)
    alternates: list[dict[str, str]] = Field(default_factory=list, sa_column=Column(JSON))
    translation_of: int | None = None  # set when this is another-language copy of a kept article
    word_count: int = 0
    simhash: str = ""  # 64-bit hex
    extractor: str = "trafilatura"
    fetched_at: datetime = Field(default_factory=utcnow)

    # Ranking
    score: float = 0.0
    score_parts: dict[str, float] = Field(default_factory=dict, sa_column=Column(JSON))
    keywords_matched: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    rank: int | None = None
    duplicate_of: int | None = None

    selected: bool = True
    saved: bool = False
    file_number: int | None = None


class SavedFile(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    search_id: int = Field(foreign_key="search.id", index=True)
    article_id: int | None = Field(default=None, foreign_key="article.id", index=True)
    format: str
    path: str
    created_at: datetime = Field(default_factory=utcnow)


class PageCache(SQLModel, table=True):
    """Raw fetched responses, reused for ``fetch.cache_days``."""

    url: str = Field(primary_key=True)  # normalized request URL
    final_url: str
    status_code: int
    content_type: str = ""
    body: bytes = Field(default=b"", sa_column=Column(LargeBinary))
    fetched_at: datetime = Field(default_factory=utcnow, index=True)


class Job(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    kind: str = JobKind.SEARCH
    search_id: int = Field(foreign_key="search.id", index=True)
    batch_id: int | None = Field(default=None, foreign_key="batch.id", index=True)
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    status: str = Field(default=JobStatus.QUEUED, index=True)
    attempts: int = 0
    error: str | None = None
    progress: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Draft(SQLModel, table=True):
    """A new article written by Claude from several gathered articles (Write page)."""

    id: int | None = Field(default=None, primary_key=True)
    search_id: int = Field(foreign_key="search.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    title: str = ""
    keyword: str = ""
    language: str = "uk"
    template: str = ""
    notes: str = Field(default="", sa_column=Column(Text))
    model: str = ""
    source_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    markdown: str = Field(default="", sa_column=Column(Text))
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    originality: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    path: str | None = None  # the .md file in <search folder>/drafts/
    angle: str = Field(default="", sa_column=Column(Text))
    searches: int = 0  # web searches Claude ran while researching
    search_queries: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    found_pages: list[dict[str, str]] = Field(default_factory=list, sa_column=Column(JSON))
    meta_title: str = ""
    meta_description: str = ""
    seo_keys: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    lsi: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    plan_item_id: int | None = None
    status: str = "draft"  # draft / reviewed / published (set by the user)
    fresh_checked_at: datetime | None = None  # last legal freshness check
    fresh_status: str = ""  # "ok" | "update" | "error"
    fresh_notes: str = Field(default="", sa_column=Column(Text))
    revision_of: int | None = None  # draft this version was rewritten from
    comments: str = Field(default="", sa_column=Column(Text))  # the client's comments
    published_url: str = ""  # our page with this article (for Search Console tracking)
    published_at: date | None = None
    update_of: str = ""  # URL of our existing article this draft updates ("" = a new article)


class KeywordResearch(SQLModel, table=True):
    """One keyword research run (Keyword Research page); keywords stored as JSON rows."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    seeds: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))  # {lang: seed}
    deep: bool = False
    keywords: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    errors: int = 0


class SitePage(SQLModel, table=True):
    """A page of our site or a competitor's, read from its sitemap."""

    id: int | None = Field(default=None, primary_key=True)
    site: str = Field(index=True)  # domain
    own: bool = Field(default=False, index=True)  # True = our site
    url: str = Field(index=True)
    title: str = ""
    h1: str = ""
    description: str = ""
    lastmod: str = ""
    fetched_at: datetime = Field(default_factory=utcnow)


class PlanItem(SQLModel, table=True):
    """One article in the content plan (usually one keyword cluster)."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    research_id: int | None = None
    language: str = "uk"
    main_keyword: str
    keywords: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    popularity: float = 0.0
    difficulty: float | None = None
    opportunity: float | None = None
    priority: int = 0  # lower = sooner
    status: str = Field(default="planned", index=True)
    existing_url: str = ""  # a page of ours that already covers it
    search_id: int | None = None
    draft_id: int | None = None
    error: str = ""
    notes: str = Field(default="", sa_column=Column(Text))
    batch: str = ""  # the "write next N" run this item was written in (for the cost limit)


class TrackedKeyword(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    keyword: str = Field(index=True)
    language: str = "uk"
    added_at: datetime = Field(default_factory=utcnow)
    active: bool = True


class RankCheck(SQLModel, table=True):
    """Position of our site for a tracked keyword on a given day (None = not in the top N)."""

    id: int | None = Field(default=None, primary_key=True)
    keyword_id: int = Field(foreign_key="trackedkeyword.id", index=True)
    checked_at: datetime = Field(default_factory=utcnow, index=True)
    position: int | None = None
    url: str = ""
    error: str = ""
