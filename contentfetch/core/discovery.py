"""Step 1: generate queries, run them, dedupe and filter the results."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from contentfetch.core.search import SearchAdapter, SearchError, SearchParams, SearchResult
from contentfetch.core.urls import clean_url, domain_matches, domain_of, normalize_url

log = logging.getLogger(__name__)

# Links that are never articles; recorded as skipped at discovery time.
_NON_HTML_EXT = re.compile(
    r"\.(jpe?g|png|gif|webp|svg|mp4|mp3|wav|zip|gz|rar|7z|exe|dmg|pkg|docx?|xlsx?|pptx?|csv)$", re.I
)
_PDF_EXT = re.compile(r"\.pdf$", re.I)

QUESTION_WORDS = {
    "how", "what", "why", "when", "where", "which", "who", "is", "are", "can", "does", "do",
    "як", "що", "чому", "коли", "де", "який", "яка", "які", "яке", "хто", "чи", "навіщо", "скільки",
    "как", "что", "почему", "зачем", "когда", "где", "какой", "какая", "какие", "какое", "кто",
    "ли", "сколько",
}  # fmt: skip


def is_ukrainian_site(url: str, ukrainian_domains: list[str]) -> bool:
    """A .ua domain (incl. com.ua, org.ua, …) or one of the listed Ukrainian sites."""
    host = domain_of(url)
    return host == "ua" or host.endswith(".ua") or domain_matches(url, ukrainian_domains)


# Generic zones used by sites from any country: let them through discovery when
# "Ukrainian sites only" is on and check the page itself after downloading.
GENERIC_TLDS = frozenset(
    [
        "com",
        "net",
        "org",
        "info",
        "pro",
        "biz",
        "io",
        "co",
        "me",
        "eu",
        "online",
        "site",
        "top",
        "app",
        "dev",
        "law",
        "legal",
        "club",
        "store",
        "shop",
        "blog",
        "news",
        "media",
        "agency",
        "center",
        "group",
        "one",
        "world",
        "company",
        "tech",
        "space",
        "website",
        "live",
        "life",
        "today",
        "academy",
        "education",
        "expert",
        "consulting",
        "services",
        "tips",
        "guide",
        "wiki",
        "help",
    ]
)
_UA_MARKERS = re.compile(
    r"\+380|\bгрн\b|₴|україн|украин|київ|киев|харків|харьков|одес|львів|львов|дніпр|днепр|"
    r"\bзсу\b|\bтцк\b|верховн\w* рад|кабмін|кабинет министров украины|\.gov\.ua|"
    r"hreflang=[\"']uk|lang=[\"']uk",
    re.I,
)


def ukrainian_page_reason(language: str | None, page_html: str, text: str) -> str | None:
    """For a site outside .ua: ``None`` if the page is clearly Ukrainian, else a skip reason.

    Ukrainian-language pages count as Ukrainian. Russian-language pages need at least two
    different Ukrainian signs (+380 phones, грн, Ukrainian cities, ЗСУ/ТЦК, .gov.ua links…).
    """
    if language == "uk":
        return None
    signs = {m.group(0).lower()[:5] for m in _UA_MARKERS.finditer(f"{text}\n{page_html[:300_000]}")}
    if len(signs) >= 2:
        return None
    return "not a Ukrainian site (outside .ua, no Ukrainian signs on the page)"


# Russian law, bodies and money. Ukrainian pages mention Russia (the war), but not these.
_RU_LAW = re.compile(
    r"\b(?:гк|ук|коап|тк|апк|гпк|упк|кас|фз|вс|мо|минобороны|правительств\w+|президент\w*|"
    r"граждан\w*|законодательств\w+|конституц\w+)\s+(?:рф|россии|российской федерации)\b|"
    r"российск\w+ импери\w+|госдум\w*|росгварди\w*|\bрубл\w+|\bруб\.|\d-фз\b|"
    r"в москве|санкт-петербург\w*",
    re.I,
)
_UA_LAW = re.compile(
    r"україн\w*|украин\w*|\bтцк\b|\bзсу\b|\bвсу\b|\bгрн\b|₴|гривен\w*|гривн\w*|"
    r"верховн\w+ рад\w+|кабмін\w*|кабмин\w*|купап|\bкуоап\b|\.gov\.ua",
    re.I,
)


def russian_page_reason(url: str, text: str = "") -> str | None:
    """Skip reason for a page about Russia: a Russian site, or a text on Russian law and life.

    Articles here are only about Ukraine. The address alone is not enough: ru.wikipedia.org is
    an .org site, and many Russian law pages live on .com.
    """
    host = domain_of(url)
    if host.rsplit(".", 1)[-1] in ("ru", "su", "рф", "xn--p1ai"):
        return "Russian site"
    if host.startswith("ru.") and not host.endswith(".ua"):
        return "Russian edition of an international site"
    ru = len(_RU_LAW.findall(text))
    if ru >= 3 and ru > len(_UA_LAW.findall(text)):
        return "about Russia (its law, bodies or money), not Ukraine"
    return None


def language_section(url: str, sections: dict[str, list[str]]) -> str | None:
    """Language of a site section from the URL path (``site.ua/ru/...`` → ``ru``)."""
    first = urlsplit(url).path.strip("/").split("/", 1)[0].lower()
    if not first:
        return None
    for lang, markers in sections.items():
        if first in markers:
            return lang
    return None


def generate_queries(
    primary: str,
    secondary: list[str],
    templates: list[str],
    include_domains: list[str] | None = None,
    max_queries: int = 8,
) -> list[str]:
    """Build rule-based query variants (no AI).

    Order: the bare keyword, then secondaries and templates in turn ("{kw} строки",
    "{kw} що робити", ...), so the limit never cuts off the questions. A secondary of two or
    more words is a query of its own; a single word is added to the keyword. With
    include-only domains, the top queries are repeated with ``site:`` for each domain.
    """
    primary = " ".join(primary.split())
    secondary = [" ".join(s.split()) for s in secondary if s.strip()]
    # Templates without a bare "{kw}" (Russian: always "… в Украине") leave the bare one out.
    base: list[str] = [primary] if "{kw}" in templates or not templates else []
    extra = [s if len(s.split()) > 1 else f"{primary} {s}" for s in secondary]
    asked: list[str] = []
    first_word = primary.split()[0].casefold() if primary else ""
    for t in templates:
        prefix = t.split("{kw}")[0].strip().casefold()
        # "how to {kw}" makes no sense when the keyword is already "how to ..." or "як ..."
        if prefix and (first_word in QUESTION_WORDS or primary.casefold().startswith(prefix)):
            continue
        asked.append(t.format(kw=primary))
    asked = [q for q in asked if q.casefold() != primary.casefold()]
    for i in range(max(len(extra), len(asked))):
        base += extra[i : i + 1] + asked[i : i + 1]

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


def plan_queries(
    primary: str,
    secondary: list[str],
    languages: list[str],
    variants: dict[str, str],
    templates: dict[str, list[str]],
    include_domains: list[str] | None,
    max_queries: int,
) -> list[tuple[str, str]]:
    """(query, language) pairs for every accepted language, interleaved.

    The first language uses the primary keyword (+ secondaries). Other languages use
    their keyword variant with that language's templates; without a variant only the bare
    keyword is sent in that language (mixing "как" with a Ukrainian keyword helps no one).
    """
    per_lang: list[list[tuple[str, str]]] = []
    for i, lang in enumerate(languages):
        variant = (variants.get(lang) or "").strip()
        if i == 0:
            qs = generate_queries(
                primary, secondary, templates.get(lang, ["{kw}"]), include_domains, max_queries
            )
        elif variant:
            qs = generate_queries(
                variant, [], templates.get(lang, ["{kw}"]), include_domains, max_queries
            )
        else:
            qs = generate_queries(primary, [], ["{kw}"], include_domains, 1)
        per_lang.append([(q, lang) for q in qs])
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for i in range(max((len(x) for x in per_lang), default=0)):
        for pairs in per_lang:
            if i < len(pairs) and pairs[i] not in seen:
                seen.add(pairs[i])
                out.append(pairs[i])
    return out


_UK_ONLY = re.compile(r"[іїєґ]", re.I)
_RU_ONLY = re.compile(r"[ыэъё]", re.I)
_CYR = re.compile(r"[а-яіїєґё]", re.I)
_LATIN = re.compile(r"[a-z]", re.I)


def parse_custom_query(line: str, languages: list[str], known: list[str]) -> tuple[str, str] | None:
    """One user query → (text, language). ``"ru: …"`` forces the language.

    Otherwise the letters decide: і/ї/є/ґ → Ukrainian, ы/э/ъ/ё → Russian, Latin only →
    English (if selected). Then the language detector, but only when it is clearly sure
    (short queries are hard); anything else goes to the first selected language.
    """
    q = " ".join(line.split())
    if not q:
        return None
    m = re.match(r"^([a-z]{2})\s*:\s*(.+)$", q, re.I)
    if m and m.group(1).lower() in known:
        return m.group(2).strip(), m.group(1).lower()
    default = languages[0] if languages else "uk"
    if _UK_ONLY.search(q) and "uk" in languages:
        return q, "uk"
    if _RU_ONLY.search(q) and "ru" in languages:
        return q, "ru"
    if _LATIN.search(q) and not _CYR.search(q) and "en" in languages:
        return q, "en"
    if "uk" in languages and "ru" in languages and _CYR.search(q):
        import py3langid

        scores = dict(py3langid.rank(q))
        diff = scores.get("ru", 0.0) - scores.get("uk", 0.0)
        if abs(diff) >= 4:  # measured: wrong guesses had margins < 3.5
            return q, "ru" if diff > 0 else "uk"
    return q, default


def custom_query_plan(
    lines: list[str], languages: list[str], known: list[str]
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for line in lines:
        parsed = parse_custom_query(line, languages, known)
        if parsed and parsed not in out:
            out.append(parsed)
    return out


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
    *,
    blocked_tlds: list[str] | None = None,
    ukrainian_only: bool = False,
    ukrainian_domains: list[str] | None = None,
    accepted_languages: list[str] | None = None,
    language_sections: dict[str, list[str]] | None = None,
) -> str | None:
    """Why a search result should not be fetched, or ``None`` if it's fine."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return f"unsupported URL scheme ({parts.scheme or 'none'})"
    if blocked_domains and domain_matches(url, blocked_domains):
        return "blocked domain"
    tld = domain_of(url).rsplit(".", 1)[-1]
    if blocked_tlds and tld in blocked_tlds:
        return f"blocked top-level domain (.{tld})"
    if ukrainian_only and not include_domains and (reason := russian_page_reason(url)):
        return reason
    if non_article_domains and domain_matches(url, non_article_domains):
        return "video/social media page, not an article"
    if include_domains and not domain_matches(url, include_domains):
        return "outside include-only domains"
    if (
        ukrainian_only
        and not include_domains
        and not is_ukrainian_site(url, ukrainian_domains or [])
        and tld not in GENERIC_TLDS
    ):
        return f"not a Ukrainian site (.{tld} is another country's domain)"
    if accepted_languages and language_sections:
        section = language_section(url, language_sections)
        if section and section not in accepted_languages:
            return f"{section} language section of the site (not a selected language)"
    m = _NON_HTML_EXT.search(parts.path)
    if m:
        return f"non-HTML file ({m.group(0).lower()})"
    if not enable_pdf and _PDF_EXT.search(parts.path):
        return "non-HTML file (.pdf; enable PDF support in Settings)"
    return None


async def discover(
    adapter: SearchAdapter,
    client: httpx.AsyncClient,
    queries: Sequence[str | tuple[str, str]],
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
    blocked_tlds: list[str] | None = None,
    ukrainian_only: bool = False,
    ukrainian_domains: list[str] | None = None,
    accepted_languages: list[str] | None = None,
    language_sections: dict[str, list[str]] | None = None,
) -> DiscoveryOutcome:
    """Run every query over ``max_pages`` result pages and return deduped candidates.

    A query can be ``(text, language)`` to send it in another language than ``language``,
    so one search can query Ukrainian and Russian results.

    Results are interleaved by position (all #1 results first, then #2, ...) so the
    ``limit`` keeps the best results of every query. A query that fails is recorded in
    ``errors`` and the others continue; if *all* queries fail, ``SearchError`` is raised.
    """
    plan = [(q, language) if isinstance(q, str) else q for q in queries]
    outcome = DiscoveryOutcome(
        queries=[q if lang == language else f"{q} [{lang}]" for q, lang in plan]
    )
    raw: list[tuple[int, int, SearchResult]] = []
    ok_queries = 0
    pages = max_pages if adapter.supports_paging else 1
    for qi, (q, q_lang) in enumerate(plan):
        q_ok = False
        for page in range(1, pages + 1):
            params = SearchParams(q, q_lang, region, date_filter, page, results_per_query)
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
    if plan and ok_queries == 0:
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
            cleaned.url,
            include_domains,
            blocked_domains,
            enable_pdf,
            non_article_domains,
            blocked_tlds=blocked_tlds,
            ukrainian_only=ukrainian_only,
            ukrainian_domains=ukrainian_domains,
            accepted_languages=accepted_languages,
            language_sections=language_sections,
        )
        if reason:
            outcome.skipped.append((cleaned, reason))
        elif len(outcome.candidates) < limit:
            outcome.candidates.append(cleaned)
    return outcome
