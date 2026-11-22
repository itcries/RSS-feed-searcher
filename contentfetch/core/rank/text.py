"""Tokenization with light, dependency-free stemming for Ukrainian, Russian and English."""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_CYRILLIC_RE = re.compile(r"[а-яіїєґё]", re.I)

STOPWORDS = {
    # English
    "a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "is", "are", "how", "what",
    "why", "with", "at", "by", "from", "it", "its", "be", "do", "does", "your", "you", "best",
    "guide", "tips", "explained", "practices",
    # Ukrainian
    "і", "й", "та", "в", "у", "на", "з", "із", "зі", "до", "для", "що", "як", "це", "чи", "про",
    "від", "по", "за", "таке", "поради", "посібник", "пояснення", "інструкція", "огляд",
    "україні", "також", "або", "але", "щоб", "які", "який", "яка",
    # Russian
    "и", "во", "не", "что", "как", "с", "со", "к", "ко", "из", "о", "об", "от", "при", "или",
    "а", "но", "же", "ли", "бы", "то", "это", "так", "такое", "советы", "руководство",
    "инструкция", "обзор", "украине", "также", "чтобы", "какие", "какой", "какая",
}  # fmt: skip

# Ukrainian + Russian inflection endings, longest first so "ами" is tried before "и".
_CYR_SUFFIXES = sorted(
    set(
        [
            "ами",
            "ями",
            "ові",
            "еві",
            "ого",
            "ому",
            "ими",
            "іми",
            "ій",
            "ої",
            "ою",
            "ею",
            "ах",
            "ях",
            "ам",
            "ям",
            "ом",
            "ем",
            "ів",
            "їв",
            "ий",
            "их",
            "им",
            "ти",
            "ся",
            "ть",
            "ла",
            "ли",
            "ло",
            "на",
            "ні",
            "ну",
            "не",
            "ня",
            "ню",
            "а",
            "я",
            "у",
            "ю",
            "і",
            "ї",
            "и",
            "е",
            "о",
            "ь",
            "й",
            "ться",
            "тся",
            "его",
            "ему",
            "ыми",
            "ая",
            "яя",
            "ое",
            "ее",
            "ые",
            "ие",
            "ый",
            "ой",
            "ую",
            "юю",
            "ов",
            "ев",
            "ей",
            "ы",
        ]
    ),
    key=len,
    reverse=True,
)


def stem(token: str) -> str:
    """Very light stemmer: "каву"/"кава", "статьи"/"статья", "brews"/"brew" match."""
    t = token.lower()
    if _CYRILLIC_RE.search(t):
        t = t.replace("ё", "е").replace("'", "").replace("’", "")
        for suf in _CYR_SUFFIXES:
            if len(t) - len(suf) >= 3 and t.endswith(suf):
                return t[: -len(suf)]
        return t
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 5 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 4 and t.endswith("ed"):
        return t[:-2]
    if len(t) > 3 and t.endswith("es") and t[-3] in "sxz":
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokenize(text: str, drop_stopwords: bool = False) -> list[str]:
    """Lowercased, stemmed word tokens."""
    words = _TOKEN_RE.findall(text.lower().replace("’", "'"))
    if drop_stopwords:
        words = [w for w in words if w not in STOPWORDS]
    return [stem(w) for w in words]


def query_terms(keywords: list[str]) -> list[str]:
    """Distinct stemmed content words of the keywords (stopwords removed, order kept)."""
    out: list[str] = []
    for kw in keywords:
        toks = tokenize(kw, drop_stopwords=True) or tokenize(kw)
        for t in toks:
            if t not in out:
                out.append(t)
    return out
