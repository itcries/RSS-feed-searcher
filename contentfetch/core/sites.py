"""Site index (ours and competitors'): pages from the sitemap, with title, H1 and description.

Used for: the cannibalisation check (do we already have a page for this keyword?), internal
link suggestions for new articles, and the competitor gap analysis. Fetching goes through the
normal polite ``Fetcher`` (robots.txt, per-site delay, page cache).
"""

from __future__ import annotations

import gzip
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

from lxml import etree
from lxml import html as lxml_html
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, delete, select

from contentfetch.config import AppConfig
from contentfetch.core.extract.extractor import clean_title
from contentfetch.core.fetch.cache import PageCacheStore
from contentfetch.core.fetch.fetcher import Fetcher
from contentfetch.core.rank.text import tokenize
from contentfetch.core.urls import domain_of
from contentfetch.db.models import SitePage, utcnow

# URLs that are not articles or service pages.
_SKIP_URL = re.compile(
    r"/(tag|tags|category|categories|author|page|feed|wp-json|wp-content|cart|checkout|"
    r"account|login|search|amp)(/|$)|\?|\.(jpe?g|png|gif|webp|svg|pdf|docx?|xlsx?|zip|xml)$",
    re.I,
)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_LANG_PREFIX = re.compile(r"^/(ru|en|uk|ua)(?=/)", re.I)
SITEMAP_TYPES = ("text/xml", "application/xml", "text/plain", "application/x-gzip",
                 "application/gzip", "application/octet-stream")  # fmt: skip
SITEMAP_PATHS = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml", "/sitemap-index.xml")


def normalize_site(url_or_domain: str) -> str:
    """``https://www.moepravo.ua/x`` / ``moepravo.ua`` → ``https://moepravo.ua``."""
    s = url_or_domain.strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    parts = urlsplit(s)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def _xml(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    try:
        return etree.fromstring(body, parser=etree.XMLParser(recover=True, resolve_entities=False))
    except (etree.XMLSyntaxError, ValueError):
        return None


def parse_sitemap(body: bytes) -> tuple[list[tuple[str, str]], list[str]]:
    """(pages as (url, lastmod), child sitemaps) from a sitemap or sitemap index."""
    root = _xml(body)
    if root is None:
        return [], []
    pages: list[tuple[str, str]] = []
    children: list[str] = []
    for el in root.iter():
        tag = etree.QName(el).localname if isinstance(el.tag, str) else ""
        if tag not in ("url", "sitemap"):
            continue
        loc = lastmod = ""
        for child in el:
            name = etree.QName(child).localname if isinstance(child.tag, str) else ""
            if name == "loc":
                loc = (child.text or "").strip()
            elif name == "lastmod":
                lastmod = (child.text or "").strip()[:10]
        if loc:
            (children.append(loc) if tag == "sitemap" else pages.append((loc, lastmod)))
    return pages, children


def page_meta(page_html: str, url: str = "") -> tuple[str, str, str]:
    """(title, h1, meta description) of a page."""
    try:
        tree = lxml_html.fromstring(page_html)
    except (ValueError, etree.ParserError):
        return "", "", ""
    title = " ".join((tree.findtext(".//title") or "").split())
    h1s = tree.xpath("//h1")
    h1 = " ".join(h1s[0].text_content().split()) if h1s else ""
    desc = tree.xpath("//meta[@name='description']/@content")
    site_name = tree.xpath("//meta[@property='og:site_name']/@content")
    title = (
        clean_title(title, str(site_name[0]) if site_name else None, domain_of(url))
        if title
        else ""
    )
    return title, h1, " ".join(str(desc[0]).split()) if desc else ""


async def discover_urls(fetcher: Fetcher, site: str, limit: int) -> list[tuple[str, str]]:
    """Article-like page URLs (with lastmod) from robots.txt sitemaps or the usual paths."""
    site = normalize_site(site)
    host = domain_of(site)
    fetcher.accept_extra = SITEMAP_TYPES
    queue: list[str] = []
    robots = await fetcher.fetch(site + "/robots.txt")
    if robots.ok:
        for line in robots.body.decode("utf-8", "replace").splitlines():
            if line.lower().startswith("sitemap:"):
                queue.append(line.split(":", 1)[1].strip())
    queue += [site + p for p in SITEMAP_PATHS]
    seen: set[str] = set()
    pages: dict[str, str] = {}
    while queue and len(pages) < limit and len(seen) < 60:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        r = await fetcher.fetch(sm)
        if not r.ok:
            continue
        found, children = parse_sitemap(r.body)
        # Post sitemaps first: they hold the articles.
        queue = sorted(children, key=lambda u: ("post" not in u and "article" not in u, u)) + queue
        for url, lastmod in found:
            if domain_of(url) == host and not _SKIP_URL.search(url):
                pages.setdefault(url.split("#")[0], lastmod if _DATE.match(lastmod) else "")
        if found and len(pages) >= limit:
            break
    # One language version per page (site.ua/ru/x duplicates site.ua/x); newest first.
    by_path: dict[str, tuple[str, str]] = {}
    for url, lastmod in pages.items():
        path = _LANG_PREFIX.sub("", urlsplit(url).path)
        if path not in by_path or _LANG_PREFIX.search(by_path[path][0]):
            by_path[path] = (url, lastmod)
    return sorted(by_path.values(), key=lambda x: x[1], reverse=True)[:limit]


async def index_site(
    engine: Engine,
    cfg: AppConfig,
    site: str,
    own: bool,
    limit: int | None = None,
    progress: Callable[[int, int], Any] | None = None,
) -> int:
    """Read the site's sitemap and each page's title/H1/description into ``SitePage``."""
    site = normalize_site(site)
    host = domain_of(site)
    limit = limit or cfg.site.max_pages
    async with Fetcher(cfg.fetch, PageCacheStore(engine, cfg.fetch.cache_days)) as fetcher:
        urls = await discover_urls(fetcher, site, limit)
        rows: list[SitePage] = []
        for i, (url, lastmod) in enumerate(urls, start=1):
            r = await fetcher.fetch(url)
            if r.ok and not r.is_pdf:
                title, h1, desc = page_meta(r.body.decode("utf-8", "replace"), url)
                rows.append(SitePage(site=host, own=own, url=url, title=title, h1=h1,
                                     description=desc, lastmod=lastmod))  # fmt: skip
            if progress:
                progress(i, len(urls))
    with Session(engine) as s:
        s.exec(delete(SitePage).where(col(SitePage.site) == host))
        for row in rows:
            row.fetched_at = utcnow()
            s.add(row)
        s.commit()
    return len(rows)


def site_pages(engine: Engine, own: bool | None = None, site: str | None = None) -> list[SitePage]:
    with Session(engine) as s:
        q = select(SitePage)
        if own is not None:
            q = q.where(SitePage.own == own)
        if site:
            q = q.where(SitePage.site == domain_of(normalize_site(site)))
        return list(s.exec(q).all())


# --------------------------------------------------------------------------- matching


def _stems(text: str) -> set[str]:
    return {w for w in tokenize(text, drop_stopwords=True) if len(w) > 1}


@dataclass
class Match:
    url: str
    title: str
    score: float  # 0–1 share of the keyword's words in the page title/H1


def covering_page(keyword: str, pages: list[SitePage], min_share: float = 0.75) -> Match | None:
    """Our page whose title or H1 already has most of the keyword's words (cannibalisation)."""
    words = _stems(keyword)
    if not words:
        return None
    best: Match | None = None
    for p in pages:
        have = _stems(f"{p.title} {p.h1}")
        share = len(words & have) / len(words)
        if share >= min_share and (best is None or share > best.score):
            best = Match(p.url, p.title or p.h1, round(share, 2))
    return best


def related_pages(text: str, pages: list[SitePage], limit: int = 5,
                  exclude: str = "") -> list[Match]:  # fmt: skip
    """Our pages most related to ``text`` (for internal links), by shared title words."""
    words = _stems(text)
    scored: list[Match] = []
    for p in pages:
        if exclude and p.url.rstrip("/") == exclude.rstrip("/"):
            continue
        have = _stems(f"{p.title} {p.h1}")
        if not have:
            continue
        common = words & have
        score = len(common) / len(have)  # how much of the page's topic the text covers
        if len(common) >= 2 and score >= 0.4:
            scored.append(Match(p.url, p.title or p.h1, round(score, 2)))
    scored.sort(key=lambda m: -m.score)
    return scored[:limit]


def competitor_gaps(
    competitor: list[SitePage], ours: list[str], threshold: float = 0.5
) -> list[tuple[SitePage, float]]:
    """Competitor pages whose topic (title/H1) none of ``ours`` (titles/keywords) covers.

    Similarity is the share of the competitor title's words found in our best-matching
    title; below ``threshold`` it's a gap. Returns (page, best similarity), most distinct first.
    """
    our_sets = [_stems(t) for t in ours if t.strip()]
    out: list[tuple[SitePage, float]] = []
    for p in competitor:
        words = _stems(p.h1 or p.title)
        if len(words) < 2:
            continue
        best = max((len(words & o) / len(words) for o in our_sets), default=0.0)
        if best < threshold:
            out.append((p, round(best, 2)))
    out.sort(key=lambda x: x[1])
    return out


def topic_of(page: SitePage) -> str:
    """A searchable topic phrase from a page title: without the site name and filler."""
    t = page.h1 or page.title
    t = re.split(r"\s[|–—-]\s", t)[0]
    return " ".join(t.split()).strip(" .:")


def absolute(site: str, path: str) -> str:
    return urljoin(normalize_site(site) + "/", path)
