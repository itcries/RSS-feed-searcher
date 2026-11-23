"""Specific terms in a query: numbers and codes such as "74а", "402", "№686", "iPhone 15".

General words ("оскарження", "рішення", "ВЛК") match thousands of pages; a specific term is
what the user is really after. Pages that mention it rank higher, extra search queries
target it, and pages that never mention it are pushed down.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from contentfetch.core.rank.text import STOPWORDS, tokenize

# A token with a digit: 74а, 74-а, 402, №686, 2.3, iphone15. Years and single digits are
# too common to be specific.
_TOKEN_RE = re.compile(r"№?\s?[^\W_]*\d[\w\-–.]*", re.UNICODE)
_YEAR_RE = re.compile(r"^(19[5-9]\d|20[0-4]\d)$")
_LETTERS = "a-zа-яіїєґё"
_ARTICLE_WORDS = {"uk": "стаття", "ru": "статья", "en": "article"}


@dataclass(frozen=True)
class SpecificTerm:
    raw: str  # as typed, e.g. "74а"
    number: str  # "74"
    suffix: str  # "а" (letter after the number), "" if none

    def exact(self) -> re.Pattern[str]:
        """The term itself, allowing "74а", "74 а", "74-а", "74 «а»", "74(а)"."""
        if not self.suffix:
            return re.compile(rf"(?<![\d.,]){re.escape(self.number)}(?![\d])", re.I)
        sep = r"\s?[-–«\"'“„(]?\s?"
        return re.compile(
            rf"(?<![\d.,]){re.escape(self.number)}{sep}{re.escape(self.suffix)}(?![{_LETTERS}\d])",
            re.I,
        )

    def partial(self) -> re.Pattern[str] | None:
        """Only the number in a legal/numbered context ("стаття 74", "ст. 74", "пункт 74")."""
        if not self.suffix:
            return None
        n = re.escape(self.number)
        return re.compile(
            rf"(?:стат\w*|ст\.|пункт\w*|п\.|№|article|art\.|розділ\w*|графа)\s?{n}(?!\d)"
            rf"|(?<![\d.,]){n}(?!\d)\s?(?:стат\w*|ст\.|пункт\w*)",
            re.I,
        )


def specific_terms(texts: list[str]) -> list[SpecificTerm]:
    """Specific terms in the keywords/queries, deduplicated (order kept)."""
    out: dict[str, SpecificTerm] = {}
    for text in texts:
        for m in _TOKEN_RE.finditer(text or ""):
            raw = m.group(0).strip("№ -–.").strip()
            mm = re.match(rf"^(\d+(?:[.,]\d+)?)[-–\s]?([{_LETTERS}]{{0,3}})$", raw, re.I)
            if mm:
                number, suffix = mm.group(1), mm.group(2).lower()
            else:  # codes like "iphone15", "a7": match as written
                number, suffix = raw.lower(), ""
            if not suffix and (_YEAR_RE.match(number) or len(number) < 2):
                continue
            key = f"{number}{suffix}"
            out.setdefault(key, SpecificTerm(raw=raw, number=number, suffix=suffix))
    return list(out.values())


def topic_stems(keywords: list[str]) -> set[str]:
    """Stemmed content words of the keywords, without the specific terms themselves."""
    return {w for k in keywords for w in tokenize(k, drop_stopwords=True) if len(w) >= 3}


def _near_topic(text: str, start: int, end: int, topic: set[str], window: int = 120) -> bool:
    if not topic:
        return True
    around = text[max(0, start - window) : end + window]
    return bool(topic & set(tokenize(around)))


def coverage(
    terms: list[SpecificTerm], text: str, topic: set[str] | None = None, title: str | None = None
) -> tuple[float, list[str]]:
    """0..1 share of terms found, and the found ones.

    Exact ("74а") = 1. The number in a legal context ("стаття 74") = 0.5, but only when a
    topic word (e.g. "ВЛК") is nearby and, if ``title`` (title + headings) is given, the page
    title or headings name the topic too: every code and law has an article 74.
    """
    if not terms:
        return 1.0, []
    on_topic = not topic or title is None or bool(topic & set(tokenize(title)))
    total = 0.0
    found: list[str] = []
    for t in terms:
        if t.exact().search(text):
            total += 1
            found.append(t.raw)
            continue
        p = t.partial()
        if p is None or not on_topic:
            continue
        for m in p.finditer(text):
            if _near_topic(text, m.start(), m.end(), topic or set()):
                total += 0.5
                break
    return total / len(terms), found


def precision_queries(text: str, language: str, limit: int = 3) -> list[str]:
    """Extra search queries that target the specific terms of ``text``."""
    terms = specific_terms([text])
    if not terms:
        return []
    words = [w for w in re.findall(r"[^\W\d_]+", text.lower()) if w not in STOPWORDS]
    raw_set = {t.raw.lower() for t in terms}
    core = " ".join(w for w in words if w not in raw_set)
    short = " ".join(core.split()[:3])
    out: list[str] = []
    for t in terms:
        rest = text.replace(t.raw, "").split()
        out.append(" ".join([*rest, f'"{t.raw}"']).strip())
        if t.suffix:
            article = _ARTICLE_WORDS.get(language, "стаття")
            out.append(f"{article} {t.number} {short}".strip())
            out.append(f'"{t.number} {t.suffix}" {short}'.strip())
    return list(dict.fromkeys(q for q in out if q))[: limit * len(terms)]
