"""Main-article extraction: trafilatura first, readability-lxml as fallback."""

from __future__ import annotations

import logging
import math
import re
import warnings
from dataclasses import dataclass, field
from datetime import date

import trafilatura
from lxml import html as lxml_html
from trafilatura.utils import decode_file

from contentfetch.core.urls import domain_of

log = logging.getLogger(__name__)

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$", re.M)
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\((https?://[^)\s]+)(?:\s+\"[^\"]*\")?\)")
_CANONICAL_RE = re.compile(r"<link[^>]+rel=[\"']canonical[\"'][^>]*>", re.I)
_HREF_RE = re.compile(r"href=[\"']([^\"']+)[\"']", re.I)

_TRAF_OPTS = dict(
    include_tables=True,
    include_images=True,
    include_links=True,
    include_formatting=True,
    include_comments=False,
    deduplicate=False,
)


@dataclass
class Extracted:
    title: str
    text: str
    markdown: str
    html: str
    author: str | None = None
    published: date | None = None
    updated: date | None = None
    site_name: str | None = None
    language: str | None = None
    canonical_url: str | None = None
    image_url: str | None = None
    headings: list[dict[str, object]] = field(default_factory=list)
    alternates: list[dict[str, str]] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)
    word_count: int = 0
    extractor: str = "trafilatura"


def decode_html(body: bytes) -> str:
    """Decode bytes using the page's declared/detected charset."""
    return decode_file(body)


def count_words(text: str) -> int:
    return len(_WORD_RE.findall(text))


def detect_language(text: str) -> tuple[str | None, float]:
    """(ISO 639-1 code, confidence 0-1) using py3langid; ``(None, 0)`` for too little text."""
    sample = text[:6000]
    if count_words(sample) < 20:
        return None, 0.0
    import py3langid

    ranked = py3langid.rank(sample)
    top_lang, top_score = ranked[0]
    z = sum(math.exp(s - top_score) for _, s in ranked)
    return str(top_lang), 1.0 / z


def parse_headings(markdown: str) -> list[dict[str, object]]:
    return [
        {"level": len(m.group(1)), "text": m.group(2).strip()}
        for m in _MD_HEADING_RE.finditer(markdown)
    ]


def parse_links(markdown: str, page_url: str) -> list[dict[str, str]]:
    """Links inside the article body, each marked internal/external to the page's site."""
    site = domain_of(page_url)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in _MD_LINK_RE.finditer(markdown):
        url = m.group(2)
        if url in seen:
            continue
        seen.add(url)
        kind = "internal" if domain_of(url) == site else "external"
        out.append({"text": m.group(1).strip(), "url": url, "type": kind})
    return out


_TITLE_SEPS = (" | ", " — ", " – ", " - ", " :: ", " · ", " » ")


def clean_title(title: str, site_name: str | None, domain: str) -> str:
    """Strip a trailing " | Site Name" style suffix that repeats the site's name."""
    t = " ".join((title or "").split())
    names = {n.casefold() for n in (site_name, domain, domain.split(".")[0]) if n}
    if site_name:
        names.add(site_name.split(" | ")[0].casefold())
    for _ in range(2):
        for sep in _TITLE_SEPS:
            if sep not in t:
                continue
            for name in sorted(names, key=len, reverse=True):
                if t.casefold().endswith(sep + name) and len(t) > len(name) + len(sep) + 8:
                    t = t[: -len(sep + name)].strip()
                    break
            head, _, tail = t.rpartition(sep)
            tail_cf = tail.casefold().replace(" ", "")
            if (
                head
                and len(head) > 8
                and any(
                    n.replace(" ", "") in tail_cf or tail_cf in n.replace(" ", "")
                    for n in names
                    if len(n) > 3
                )
            ):
                t = head.strip()
    return t


_ROLE_WORDS = {
    "editor", "senior", "writer", "journalist", "expert", "contributor", "author", "staff",
    "reporter", "founder", "ceo", "експерт", "редактор", "автор", "журналіст", "журналістка",
    "засновник", "засновниця", "копірайтер", "бариста",
}  # fmt: skip


def clean_author(author: str | None) -> str | None:
    """Trim bylines that swallowed a bio/job title ("Jane Doe Senior Editor Coffee Expert...")."""
    if not author:
        return None
    a = " ".join(author.split()).strip(" ,;|-")
    words = a.split()
    cut = next(
        (i for i, w in enumerate(words) if i >= 1 and w.strip(",.").casefold() in _ROLE_WORDS), None
    )
    if cut is not None:
        words = words[:cut]
    elif ";" not in a and "," not in a and len(words) > 6:
        words = words[:3]
    a = " ".join(words).strip(" ,;|-")
    return a[:120] or None


_ALT_RE = re.compile(r"<link\b[^>]*\bhreflang=[\"']?([A-Za-z-]+)[^>]*>", re.I)


def find_alternates(html: str, page_url: str) -> list[dict[str, str]]:
    """``<link rel="alternate" hreflang=…>`` versions of this page in other languages."""
    from urllib.parse import urljoin

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in _ALT_RE.finditer(html[:300_000]):
        tag = m.group(0)
        if "alternate" not in tag.lower():
            continue
        h = _HREF_RE.search(tag)
        lang = m.group(1).split("-")[0].lower()
        if not h or lang in ("x", ""):  # x-default
            continue
        url = urljoin(page_url, h.group(1).strip())
        if url not in seen:
            seen.add(url)
            out.append({"lang": lang, "url": url})
    return out


def find_canonical(html: str) -> str | None:
    m = _CANONICAL_RE.search(html[:200_000])
    if not m:
        return None
    h = _HREF_RE.search(m.group(0))
    if h and h.group(1).startswith("http"):
        return h.group(1).strip()
    return None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def find_dates(html: str, url: str) -> tuple[date | None, date | None]:
    """(published, updated) via htmldate. ``updated`` only if later than published."""
    from htmldate import find_date

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            published = _parse_date(
                find_date(html, extensive_search=False, original_date=True, url=url)
            )
            latest = _parse_date(
                find_date(html, extensive_search=False, original_date=False, url=url)
            )
        except Exception:  # htmldate can choke on odd markup; dates are optional
            log.debug("date extraction failed", exc_info=True)
            return None, None
    updated = latest if latest and published and latest > published else None
    if published is None and latest is not None:
        published = latest
    return published, updated


def _clean_markdown(md: str) -> str:
    md = re.sub(r"\n{3,}", "\n\n", md.strip())
    return md


def _readability_fallback(html: str, url: str) -> tuple[str | None, str | None]:
    """(cleaned HTML of the main block, title) from readability-lxml."""
    try:
        from readability import Document

        doc = Document(html, url=url)
        return doc.summary(html_partial=True), doc.short_title()
    except Exception:
        log.debug("readability failed", exc_info=True)
        return None, None


def _plain_text_from_html(fragment: str) -> str:
    tree = lxml_html.fromstring(fragment)
    blocks = [
        " ".join(el.text_content().split())
        for el in tree.iter("p", "li", "h1", "h2", "h3", "h4", "blockquote", "pre", "td")
    ]
    return "\n\n".join(b for b in blocks if b)


def _trafilatura(html: str, url: str, **extra: object) -> tuple[str | None, str | None]:
    """(markdown, plain text) from trafilatura."""
    md = trafilatura.extract(html, url=url, output_format="markdown", **_TRAF_OPTS, **extra)  # type: ignore[arg-type]
    text = trafilatura.extract(
        html,
        url=url,
        output_format="txt",
        include_tables=True,
        include_comments=False,
        **extra,  # type: ignore[arg-type]
    )
    return md, text


def extract_article(html: str, url: str) -> Extracted | None:
    """Extract the main article and metadata from ``html``; ``None`` if nothing usable."""
    doc = trafilatura.bare_extraction(html, url=url, with_metadata=True, **_TRAF_OPTS)  # type: ignore[arg-type]
    meta = doc if doc is not None and not isinstance(doc, dict) else None
    md, text = _trafilatura(html, url)
    clean_html = trafilatura.extract(html, url=url, output_format="html", **_TRAF_OPTS) or ""  # type: ignore[arg-type]
    extractor = "trafilatura"
    title = (getattr(meta, "title", None) or "").strip()

    # Fallback: readability isolates the main block; trafilatura then formats it.
    if not text or count_words(text) < 50:
        summary, rtitle = _readability_fallback(html, url)
        if summary:
            wrapped = f"<html><body><article>{summary}</article></body></html>"
            md2, text2 = _trafilatura(wrapped, url, favor_recall=True)
            if not text2:
                text2 = md2 = _plain_text_from_html(summary)
            if text2 and count_words(text2) > count_words(text or ""):
                md, text, extractor = md2 or text2, text2, "readability"
                clean_html = summary
                title = title or (rtitle or "").strip()

    if not text:
        return None

    md = _clean_markdown(md or text)
    published, updated = find_dates(html, url)
    if published is None:  # dates written as Ukrainian/Russian text
        from contentfetch.core.extract.dates import find_text_date

        published = find_text_date(html, text)
    lang = getattr(meta, "language", None)
    detected, conf = detect_language(text)
    if detected and (conf >= 0.6 or not lang):
        lang = detected

    site_name = getattr(meta, "sitename", None) or None
    title = clean_title(title, site_name, domain_of(url))
    return Extracted(
        title=title,
        text=text.strip(),
        markdown=md,
        html=clean_html,
        author=clean_author(getattr(meta, "author", None)),
        published=published,
        updated=updated,
        site_name=site_name,
        language=lang,
        canonical_url=find_canonical(html),
        image_url=(getattr(meta, "image", None) or None),
        headings=parse_headings(md),
        alternates=find_alternates(html, url),
        links=parse_links(md, url),
        word_count=count_words(text),
        extractor=extractor,
    )
