"""Step 1: generate queries, run them, dedupe and filter the results."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from contentfetch.core.search import SearchAdapter, SearchError, SearchParams, SearchResult
from contentfetch.core.urls import clean_url, domain_matches, normalize_url

log = logging.getLogger(__name__)

# Links that are never articles; recorded as skipped at discovery time.
_NON_HTML_EXT = re.compile(
    r"\.(jpe?g|png|gif|webp|svg|mp4|mp3|wav|zip|gz|rar|7z|exe|dmg|pkg|docx?|xlsx?|pptx?|csv)$", re.I
)
_PDF_EXT = re.compile(r"\.pdf$", re.I)

QUESTION_WORDS = {
    "how", "what", "why", "when", "where", "which", "who", "is", "are", "can", "does", "do",
    "як", "що", "чому", "коли", "де", "який", "яка", "які", "яке", "хто", "чи", "навіщо", "скільки",
}  # fmt: skip


def generate_queries(
    primary: str,
    secondary: list[str],
    templates: list[str],
    include_domains: list[str] | None = None,
    max_queries: int = 8,
) -> list[str]:
    """Build rule-based query variants (no AI).

    Order: the bare keyword, keyword + each secondary, keyword + all secondaries, then
    templates ("{kw} guide", "how to {kw}", ...). With include-only domains, the top
    queries are repeated with ``site:`` for each domain.
    """
    primary = " ".join(primary.split())
    secondary = [" ".join(s.split()) for s in secondary if s.strip()]
    base: list[str] = [primary]
    base += [f"{primary} {s}" for s in secondary]
    if len(secondary) > 1:
        base.append(f"{primary} {' '.join(secondary)}")
    first_word = primary.split()[0].casefold() if primary else ""
    for t in templates:
        prefix = t.split("{kw}")[0].strip().casefold()
        # "how to {kw}" makes no sense when the keyword is already "how to ..." or "як ..."
        if prefix and (first_word in QUESTION_WORDS or primary.casefold().startswith(prefix)):
            continue
        base.append(t.format(kw=primary))

    seen: set[str] = set()
    unique: list[str] = []
    for q in base:
        key = q.casefold().strip()
        if key and key not in seen:
            seen.add(key)
            unique.append(q.strip())

    if include_domains:
        per_domain = max(1, math.ceil(max_queries / len(include_domains)))
        out = [f"{q} site:{d}" for d in include_domains for q in unique[:per_domain]]
        return out[: max(max_queries, len(include_domains))]
    return unique[:max_queries]


@dataclass
class DiscoveryOutcome:
    queries: list[str]
    candidates: list[SearchResult] = field(default_factory=list)
    skipped: list[tuple[SearchResult, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    raw_count: int = 0
    duplicate_count: int = 0


def filter_reason(
    url: str,
    include_domains: list[str],
    blocked_domains: list[str],
    enable_pdf: bool,
    non_article_domains: list[str] | None = None,
) -> str | None:
    """Why a search result should not be fetched, or ``None`` if it's fine."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return f"unsupported URL scheme ({parts.scheme or 'none'})"
    if blocked_domains and domain_matches(url, blocked_domains):
        return "blocked domain"
    if non_article_domains and domain_matches(url, non_article_domains):
        return "video/social media page, not an article"
    if include_domains and not domain_matches(url, include_domains):
        return "outside include-only domains"
    m = _NON_HTML_EXT.search(parts.path)
    if m:
        return f"non-HTML file ({m.group(0).lower()})"
    if not enable_pdf and _PDF_EXT.search(parts.path):
        return "non-HTML file (.pdf; enable PDF support in Settings)"
    return None


async def discover(
    adapter: SearchAdapter,
    client: httpx.AsyncClient,
    queries: list[str],
    *,
    language: str,
    region: str,
    date_filter: str,
    results_per_query: int,
    max_pages: int,
    limit: int,
    include_domains: list[str],
    blocked_domains: list[str],
    enable_pdf: bool = False,
    non_article_domains: list[str] | None = None,
) -> DiscoveryOutcome:
    """Run every query over ``max_pages`` result pages and return deduped candidates.

    Results are interleaved by position (all #1 results first, then #2, ...) so the
    ``limit`` keeps the best results of every query. A query that fails is recorded in
    ``errors`` and the others continue; if *all* queries fail, ``SearchError`` is raised.
    """
    outcome = DiscoveryOutcome(queries=queries)
    raw: list[tuple[int, int, SearchResult]] = []
    ok_queries = 0
    pages = max_pages if adapter.supports_paging else 1
    for qi, q in enumerate(queries):
        q_ok = False
        for page in range(1, pages + 1):
            params = SearchParams(q, language, region, date_filter, page, results_per_query)
            try:
                results = await adapter.search(client, params)
            except SearchError as e:
                outcome.errors.append(f"{q!r} page {page}: {e}")
                log.warning("search failed", extra={"query": q, "page": page, "error": str(e)})
                break
            q_ok = True
            raw.extend((r.position, qi, r) for r in results)
            if len(results) < results_per_query // 2:
                break  # no more pages worth asking for
        ok_queries += q_ok
    if queries and ok_queries == 0:
        raise SearchError("; ".join(outcome.errors[:3]) or "all queries failed")

    outcome.raw_count = len(raw)
    raw.sort(key=lambda t: (t[0], t[1]))
    seen: set[str] = set()
    for _, _, r in raw:
        key = normalize_url(r.url)
        if key in seen:
            outcome.duplicate_count += 1
            continue
        seen.add(key)
        cleaned = SearchResult(clean_url(r.url), r.title, r.snippet, r.query, r.position, r.engine)
        reason = filter_reason(
            cleaned.url, include_domains, blocked_domains, enable_pdf, non_article_domains
        )
        if reason:
            outcome.skipped.append((cleaned, reason))
        elif len(outcome.candidates) < limit:
            outcome.candidates.append(cleaned)
    return outcome
