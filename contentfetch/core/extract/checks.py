"""Skip checks: bot challenges, paywalls, listing pages, length, language, date window."""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from lxml import etree
from lxml import html as lxml_html

_CHALLENGE_MARKERS = [
    re.compile(p, re.I)
    for p in (
        r"<title>\s*just a moment\.\.\.\s*</title>",
        r"<title>\s*attention required!?\s*\|\s*cloudflare",
        r"cf-browser-verification|cf_chl_opt|challenge-platform/h/",
        r"<title>[^<]*(captcha|are you a robot|verify you are human|access denied)[^<]*</title>",
        r"px-captcha|_pxCaptcha|perimeterx",
        r"g-recaptcha|h-captcha|hcaptcha\.com/1/api",
        r"ddos-guard|sucuri website firewall",
    )
]
_PAYWALL_MARKERS = [
    re.compile(p, re.I)
    for p in (
        r"[\"']isAccessibleForFree[\"']\s*:\s*[\"']?false",
        r"class=[\"'][^\"']*\b(paywall|piano-paywall|tp-modal|subscriber-only|premium-content|meteredContent)\b",
        r"<meta[^>]+name=[\"']?(article:content_tier)[\"']?[^>]+content=[\"']?(locked|metered)",
    )
]
_LISTING_PATH = re.compile(
    r"/(tag|tags|category|categories|topic|topics|author|authors|archive|archives|search|label|rubric|rubrika)(/[^/]+)?/?$",
    re.I,
)
_PAGED_PATH = re.compile(r"/page/\d+/?$", re.I)
_MD_LINK_TEXT = re.compile(r"(?<!!)\[([^\]]*)\]\([^)]+\)")
_WORD_RE = re.compile(r"\w+", re.UNICODE)

DATE_WINDOWS = {"week": 7, "month": 31, "year": 366}


def challenge_reason(html_head: str) -> str | None:
    """Bot-protection / CAPTCHA interstitials. We skip them, never solve or bypass."""
    head = html_head[:60_000]
    for rx in _CHALLENGE_MARKERS:
        if rx.search(head):
            return "bot protection / CAPTCHA page; not bypassed"
    return None


def has_paywall_marker(html: str) -> bool:
    return any(rx.search(html) for rx in _PAYWALL_MARKERS)


def content_link_density(page_html: str, extracted_text: str) -> float:
    """Share of the *extracted* text's words that come from link texts in the page (0-1).

    Menus and footers don't count (they're not in the extracted text), so big site
    navigation doesn't make a real article look like a listing.
    """
    try:
        tree = lxml_html.fromstring(page_html)
    except (ValueError, etree.ParserError):
        return 0.0
    total = len(_WORD_RE.findall(extracted_text))
    if total == 0:
        return 0.0
    haystack = " ".join(extracted_text.split()).casefold()
    seen: set[str] = set()
    linked = 0
    for a in tree.iter("a"):
        t = " ".join(a.text_content().split()).casefold()
        if len(_WORD_RE.findall(t)) < 3 or t in seen:
            continue
        seen.add(t)
        if t in haystack:
            linked += len(_WORD_RE.findall(t)) * haystack.count(t)
    return min(1.0, linked / total)


def listing_reason(
    url: str,
    markdown: str,
    word_count: int,
    page_html: str | None = None,
    text: str | None = None,
) -> str | None:
    """Detect homepages, tag/category/archive pages and link-heavy listing pages."""
    parts = urlsplit(url)
    path = parts.path or "/"
    if path in ("", "/") and not parts.query:
        return "homepage, not a single article"
    if _LISTING_PATH.search(path) or _PAGED_PATH.search(path):
        return "listing/category page, not a single article"
    if "page" in parse_qs(parts.query) and word_count < 600:
        return "paginated listing page"
    if word_count > 0:
        link_words = sum(len(_WORD_RE.findall(t)) for t in _MD_LINK_TEXT.findall(markdown))
        if link_words / word_count > 0.5:
            pct = min(100, round(100 * link_words / word_count))
            return f"listing page ({pct}% of text is links)"
    if page_html and text:
        density = content_link_density(page_html, text)
        if density > 0.5:
            return f"listing page ({round(100 * density)}% of text is links)"
    return None


def language_reason(detected: str | None, expected: str) -> str | None:
    if not expected or not detected:
        return None
    if detected.split("-")[0].lower() != expected.split("-")[0].lower():
        return f"wrong language ({detected}, expected {expected})"
    return None


def date_reason(
    published: date | None, updated: date | None, date_filter: str, today: date | None = None
) -> str | None:
    """Skip articles known to be older than the window (undated articles are kept)."""
    days = DATE_WINDOWS.get(date_filter)
    newest = max((d for d in (published, updated) if d), default=None)
    if not days or newest is None:
        return None
    today = today or date.today()
    if newest < today - timedelta(days=days):
        return (
            f"older than date filter (last dated {newest.isoformat()}, filter: past {date_filter})"
        )
    return None
