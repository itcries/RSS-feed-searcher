"""Content brief built from several gathered articles (no AI).

Shared headings become the outline, headings covered by one source show gaps worth
covering, plus questions readers ask, facts with numbers (linked to their source), key
terms most sources use, and a target length.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date

from contentfetch.core.rank.text import STOPWORDS, stem

_WORD_RE = re.compile(r"[^\W\d_]+(?:['’ʼ][^\W\d_]+)*", re.UNICODE)
_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+(?=[\"«(\w])")
_HAS_NUMBER = re.compile(r"\d")


def _wordlist(text: str) -> list[str]:
    return text.split()


# Headings that are page furniture or promo blocks, not content.
_GENERIC_HEADINGS = {
    stem(w)
    for w in _wordlist(
        "зміст содержание contents коментарі комментарии comments читайте також "
        "читайте также related схожі похожие статті статьи поділитися поделиться share "
        "теги tags автор author джерела источники sources висновок вывод висновки выводы "
        "conclusion faq питання запитання вопросы поширені часті частые навігація "
        "навигация реклама"
    )
}
# A heading with any of these is an advert for the site's services.
_PROMO = {
    stem(w)
    for w in _wordlist(
        "консультацію консультацию консультація консультация запишіться запишитесь "
        "звʼяжіться свяжитесь замовити заказать підписуйтесь подписывайтесь subscribe "
        "контакти контакты"
    )
}
# Common words the general stopword list misses; never useful as "key terms".
_TERM_STOP = set(
    _wordlist(
        "якщо може можна було були буде будуть його її їх через після перед також тому "
        "тобто щоб який яка яке які котрий цього цей ця це ці того тих всіх усіх "
        "весь вся все інші інших іншого можуть повинен потрібно необхідно мають має "
        "україни україна україні році року роки рік час разі випадку випадках "
        "если может можно было были будет будут его ее их через после перед также "
        "поэтому чтобы который которая которое которые этого этот эта это эти того тех "
        "всех весь вся все другие других могут должен нужно необходимо имеют имеет "
        "украины украина году года годы время случае случаях"
    )
)
_BYLINE = re.compile(
    r"свідоцтв|свидетельств|адвокатськ\w* об|copyright|©|всі права|все права", re.I
)
_QUESTION_START = re.compile(
    r"^(як|чи|що|чому|навіщо|коли|де|скільки|який|яка|яке|які|хто|"
    r"как|ли|что|почему|зачем|когда|где|сколько|какой|какая|какое|какие|кто|"
    r"how|what|why|when|where|which|who|can|is|are|do|does|should)\b",
    re.I,
)


@dataclass
class Source:
    """One gathered article used as material."""

    n: int  # 1-based number shown in the brief and prompt
    title: str
    url: str
    domain: str
    site_name: str | None
    language: str | None
    published: date | None
    word_count: int
    markdown: str
    text: str
    headings: list[dict[str, object]] = field(default_factory=list)


@dataclass
class OutlineItem:
    heading: str
    sources: list[int]


@dataclass
class Fact:
    """A short passage that answers the query, with the number of the page it comes from."""

    text: str
    n: int
    heading: str = ""
    score: float = 0.0


@dataclass
class Brief:
    keyword: str
    sources: list[Source]
    outline: list[OutlineItem]  # covered by 2+ sources, most common first
    gaps: list[OutlineItem]  # covered by one source only
    questions: list[tuple[str, int]]  # (question, source n)
    facts: list[tuple[str, int]]  # (sentence with a number, source n)
    key_terms: list[str]
    target_words: int
    top_length: tuple[int, int] = (0, 0)  # average words of the top pages, pages counted
    # Phrases (2–3 words) several sources use: LSI / semantically related wording.
    lsi_phrases: list[str] = field(default_factory=list)
    serp_pages: int = 0  # pages the analysis covers (more than ``sources`` when the SERP is used)
    answers: list[Fact] = field(default_factory=list)  # filled by ``answers.focus_brief``


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower().replace("’", "'"))


def _content_stems(text: str) -> frozenset[str]:
    return frozenset(stem(w) for w in _words(text) if w not in STOPWORDS and len(w) > 2)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _clean_heading(text: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", str(text))  # markdown links
    text = re.sub(r"^[^\w«\"(]+", "", text)  # emoji, bullets
    text = re.sub(r"^[\d.)\s]+", "", text).strip(" *_#:")  # "1. ", bold markers
    text = re.sub(r"^[IVXLC]{1,6}[.)]\s+", "", text)  # Roman numerals: "II. Документи"
    return " ".join(text.split())


def _cluster_headings(sources: list[Source]) -> list[OutlineItem]:
    """Group similar H2/H3 headings across sources (token Jaccard >= 0.5)."""
    clusters: list[tuple[frozenset[str], list[str], set[int]]] = []
    for src in sources:
        for h in src.headings:
            level = h.get("level")
            if not isinstance(level, int) or level not in (2, 3):
                continue
            text = _clean_heading(str(h.get("text", "")))
            stems = _content_stems(text)
            if not stems or len(text) > 120 or stems <= _GENERIC_HEADINGS or stems & _PROMO:
                continue
            for key, texts, srcs in clusters:
                if _jaccard(key, stems) >= 0.5:
                    texts.append(text)
                    srcs.add(src.n)
                    break
            else:
                clusters.append((stems, [text], {src.n}))
    items = [
        OutlineItem(heading=Counter(texts).most_common(1)[0][0], sources=sorted(srcs))
        for _, texts, srcs in clusters
    ]
    items.sort(key=lambda i: -len(i.sources))
    return items


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    for para in text.split("\n"):
        out.extend(s.strip() for s in _SENT_SPLIT.split(para) if s.strip())
    return out


def _questions(sources: list[Source], limit: int = 12) -> list[tuple[str, int]]:
    seen: list[frozenset[str]] = []
    out: list[tuple[str, int]] = []
    for src in sources:
        candidates = [_clean_heading(str(h.get("text", ""))) for h in src.headings]
        candidates += [s for s in _sentences(src.text) if len(s) < 160]
        for q in candidates:
            if not q.endswith("?") or not _QUESTION_START.match(q) or len(q) < 12:
                continue
            key = _content_stems(q)
            if not key or any(_jaccard(key, k) >= 0.6 for k in seen):
                continue
            seen.append(key)
            out.append((q, src.n))
            if len(out) >= limit:
                return out
    return out


def _is_fact(s: str) -> bool:
    return (
        60 <= len(s) <= 280
        and s[0].isupper()
        and s[-1] in '.!»"'
        and bool(_HAS_NUMBER.search(s))
        and "http" not in s
        and not _BYLINE.search(s)
    )


def _facts(sources: list[Source], per_source: int = 3, limit: int = 24) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    seen: set[str] = set()
    for src in sources:
        taken = 0
        for s in _sentences(src.text):
            if taken >= per_source or len(out) >= limit:
                break
            if _is_fact(s) and s not in seen:
                seen.add(s)
                out.append((s, src.n))
                taken += 1
    return out


def _key_terms(sources: list[Source], keyword: str, limit: int = 20) -> list[str]:
    df: Counter[str] = Counter()
    tf: Counter[str] = Counter()
    forms: dict[str, Counter[str]] = defaultdict(Counter)
    kw = _content_stems(keyword)
    for src in sources:
        doc_stems: set[str] = set()
        for w in _words(src.text):
            if w in STOPWORDS or w in _TERM_STOP or len(w) < 4:
                continue
            st = stem(w)
            tf[st] += 1
            forms[st][w] += 1
            doc_stems.add(st)
        df.update(doc_stems)
    need = max(2, (len(sources) + 1) // 2)
    ranked = sorted(
        (st for st, n in df.items() if n >= need and st not in kw),
        key=lambda st: (-df[st], -tf[st]),
    )
    return [forms[st].most_common(1)[0][0] for st in ranked[:limit]]


_LSI_WORD_RE = re.compile(r"[^\W\d_]+(?:[-'’ʼ][^\W\d_]+)*", re.UNICODE)
_EDGE_STOP = set(
    _wordlist(
        "під над між без для при про через по до на за від із зі як так те той під час "
        "под над между без для при про через по до на за от из как так то тот"
    )
)


def _lsi_phrases(sources: list[Source], keyword: str, limit: int = 20) -> list[str]:
    """2–3-word phrases that several sources use, e.g. «розклад хвороб», «вища ВЛК».

    Phrases may not start or end with a stopword, and the ones that only repeat the keyword
    are left out (the keyword is handled separately).
    """
    kw = _content_stems(keyword)
    df: Counter[tuple[str, ...]] = Counter()
    tf: Counter[tuple[str, ...]] = Counter()
    forms: dict[tuple[str, ...], Counter[str]] = defaultdict(Counter)
    for src in sources:
        seen: set[tuple[str, ...]] = set()
        for sent in _sentences(src.text):
            words = _LSI_WORD_RE.findall(sent.lower().replace("’", "'"))
            for n in (2, 3):
                for i in range(len(words) - n + 1):
                    gram = words[i : i + n]
                    if {gram[0], gram[-1]} & (STOPWORDS | _EDGE_STOP):
                        continue
                    if any(len(w) < 3 for w in (gram[0], gram[-1])) or gram[0] in _TERM_STOP:
                        continue
                    key = tuple(stem(w) for w in gram)
                    if set(key) <= kw:
                        continue
                    tf[key] += 1
                    forms[key][" ".join(gram)] += 1
                    seen.add(key)
        df.update(seen)
    need = 2 if len(sources) <= 4 else 3
    ranked = sorted(
        (k for k, n in df.items() if n >= need), key=lambda k: (-df[k], -tf[k], -len(k))
    )
    out: list[tuple[str, ...]] = []
    seen_rough: set[tuple[str, ...]] = set()
    for k in ranked:
        # Skip a phrase that is part of (or contains) one already chosen, or the same words
        # in another grammatical case («виключення з …» / «виключенням з …»).
        joined = " ".join(k)
        rough = tuple(w[:5] for w in k)
        if rough in seen_rough or any(joined in " ".join(o) or " ".join(o) in joined for o in out):
            continue
        seen_rough.add(rough)
        out.append(k)
        if len(out) >= limit:
            break
    return [forms[k].most_common(1)[0][0] for k in out]


def top_length(word_counts: list[int], top: int = 10) -> tuple[int, int]:
    """(average words of the first ``top`` pages, pages counted), best page first.

    Stubs and outliers (a whole law or a catalogue) would spoil an average, so pages under 300
    words or over twice the median are left out.
    """
    words = [w for w in word_counts[:top] if w >= 300]
    if not words:
        return 0, 0
    limit = 2 * statistics.median(words)
    words = [w for w in words if w <= limit]
    return round(statistics.mean(words) / 10) * 10, len(words)


def build_brief(keyword: str, sources: list[Source], serp: list[Source] | None = None) -> Brief:
    """Brief for ``sources``; ``answers.focus_brief`` then keeps only what answers the query.

    With ``serp`` (every page the search found, same numbering), the outline, gaps, questions,
    facts and phrases describe the whole search results, not only the chosen pages.
    """
    pages = serp or sources
    outline = _cluster_headings(pages)
    length = top_length([s.word_count for s in pages])
    target = max(600, min(3000, round((length[0] or 1200) / 100) * 100))
    return Brief(
        keyword=keyword,
        sources=sources,
        outline=[i for i in outline if len(i.sources) >= 2][:25],
        gaps=[i for i in outline if len(i.sources) == 1][:15],
        questions=_questions(pages),
        facts=_facts(pages),
        key_terms=_key_terms(pages, keyword),
        lsi_phrases=_lsi_phrases(pages, keyword),
        serp_pages=len(pages),
        target_words=target,
        top_length=length,
    )


def render_brief(brief: Brief) -> str:
    """The brief as Markdown (shown on the Write page and sent to Claude): never whole texts."""
    out = [f"# Бриф: {brief.keyword}"]
    if brief.questions:
        out += ["", "## Питання, які ставлять читачі"]
        out += [f"- {q}" for q, _ in brief.questions]
    if brief.outline:
        out += ["", "## Підтеми, які є в більшості сторінок топу"]
        out += [f"- {i.heading}" for i in brief.outline]
    if brief.gaps:
        out += ["", "## Підтеми лише в одного (можлива додаткова цінність)"]
        out += [f"- {i.heading}" for i in brief.gaps]
    if brief.answers:
        out += ["", "## Відповіді зі сторінок топу (перевір перед використанням)"]
        out += [f"- {f.text} [{f.n}]" for f in brief.answers]
    if brief.lsi_phrases:
        out += ["", "## Сутності й терміни теми", ", ".join(brief.lsi_phrases)]
    used = {f.n for f in brief.answers}
    pages = [s for s in brief.sources if s.n in used or not used]
    if pages:
        out += ["", "## Звідки відповіді"]
        for s in pages:
            when = f", {s.published.isoformat()}" if s.published else ""
            out.append(f"[{s.n}] {s.title} — {s.url}{when}")
    return "\n".join(out) + "\n"
