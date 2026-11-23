"""Keyword research from search-engine autocomplete (through the local SearXNG).

A seed phrase is expanded with the suggestions people actually see while typing: the seed
itself, question words ("як …", "чи …"), the seed followed by each letter of the alphabet
and, optionally, a second level from the best first-level suggestions. There are no search
volumes (they need a paid service); instead each keyword gets a popularity score from how
often and how high it appears in the suggestions.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from contentfetch.core.rank.text import STOPWORDS, stem, tokenize

QUESTION_PREFIXES: dict[str, list[str]] = {
    "uk": ["як", "що", "чи", "коли", "скільки", "де", "чому", "який", "навіщо", "хто"],
    "ru": ["как", "что", "можно ли", "когда", "сколько", "где", "почему", "какой", "зачем", "кто"],
    "en": ["how", "what", "can", "when", "how much", "where", "why", "which", "who"],
}
ALPHABETS: dict[str, str] = {
    "uk": "абвгґдеєжзиіїйклмнопрстуфхцчшщюя",
    "ru": "абвгдежзиклмнопрстуфхцчшщэюя",
    "en": "abcdefghijklmnopqrstuvwxyz",
}

# Intent words (uk + ru). Commercial = the reader wants a service or a price.
_COMMERCIAL = re.compile(
    r"\b(адвокат\w*|юрист\w*|ціна|ціни|вартість|скільки кошту\w*|послуг\w*|консультац\w*|"
    r"відгук\w*|отзыв\w*|рейтинг\w*|найкращ\w*|лучш\w*|"
    r"замовити|допомога юрист\w*|київ\w*|львів\w*|одес\w*|харків\w*|дніпр\w*|онлайн|"
    r"цена|стоимость|сколько стоит|услуг\w*|консультац\w*|заказать|киев\w*|одесс\w*|харьков\w*)",
    re.I,
)
_INFORMATIONAL = re.compile(
    r"\b(як|що|чи|коли|скільки|де|чому|який|яка|які|навіщо|хто|зразок|приклад|строк\w*|"
    r"термін\w*|закон\w*|стаття|статті|наказ\w*|порядок|документ\w*|підстав\w*|правила|"
    r"процедур\w*|практик\w*|заяв\w*|скарг\w*|жалоб\w*|заявлени\w*|"
    r"как|что|ли|когда|сколько|где|почему|какой|какая|какие|зачем|кто|образец|пример|срок\w*|"
    r"закон\w*|статья|приказ\w*|порядок|документ\w*|основани\w*)\b",
    re.I,
)
_NAVIGATIONAL = re.compile(
    r"\b(дія|резерв\+?|оберіг|portmone|privat\w*|приват\w*|монобанк|gov\.ua|сайт|"
    r"телефон|гаряча лінія|адреса|адрес)\b",
    re.I,
)
_QUESTION = re.compile(
    r"^(як|що|чи|коли|скільки|де|чому|який|яка|які|навіщо|хто|"
    r"как|что|можно ли|когда|сколько|где|почему|какой|какая|какие|зачем|кто|"
    r"how|what|can|when|where|why|which|who)\b",
    re.I,
)

INTENT_LABELS = {
    "commercial": "Commercial (wants a lawyer/service/price)",
    "informational": "Informational (wants to know how/what)",
    "navigational": "Navigational (looks for a site/service)",
    "mixed": "Mixed / unclear",
}


@dataclass
class Keyword:
    keyword: str
    language: str
    popularity: float = 0.0  # 0–100, from how often/high it appears in suggestions
    hits: int = 0  # how many expansions returned it
    best_position: int = 99  # best position in a suggestion list (1 = top)
    sources: list[str] = field(default_factory=list)  # "seed", "question", "alphabet", "level 2"
    intent: str = "mixed"
    question: bool = False
    words: int = 0
    cluster: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_intent(keyword: str) -> str:
    if _COMMERCIAL.search(keyword):
        return "commercial"
    if _NAVIGATIONAL.search(keyword):
        return "navigational"
    if _INFORMATIONAL.search(keyword):
        return "informational"
    return "mixed"


def _normalize(q: str) -> str:
    return " ".join(q.lower().replace("’", "'").replace("ʼ", "'").split())


class Autocomplete:
    """SearXNG ``/autocompleter`` (Google suggestions by default, set in settings.yml)."""

    def __init__(self, base_url: str, client: httpx.AsyncClient, concurrency: int = 3,
                 delay: float = 0.15) -> None:  # fmt: skip
        self.url = base_url.rstrip("/") + "/autocompleter"
        self.client = client
        self.sem = asyncio.Semaphore(concurrency)
        self.delay = delay
        self.errors = 0

    async def suggest(self, query: str, language: str) -> list[str]:
        async with self.sem:
            try:
                r = await self.client.get(
                    self.url, params={"q": query, "language": f"{language}-UA"}, timeout=15
                )
                r.raise_for_status()
                data = r.json()
            except (httpx.HTTPError, ValueError):
                self.errors += 1
                return []
            finally:
                await asyncio.sleep(self.delay)
        # OpenSearch format: [query, [suggestions], …]; some versions return a plain list.
        items = (
            data[1]
            if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list)
            else data
        )
        return (
            [s for s in items if isinstance(s, str) and s.strip()]
            if isinstance(items, list)
            else []
        )


def expansions(seed: str, language: str, alphabet: bool = True) -> list[tuple[str, str]]:
    """(query to autocomplete, source label) for one seed."""
    seed = _normalize(seed)
    out = [(seed, "seed"), (seed + " ", "seed")]
    out += [(f"{p} {seed}", "question") for p in QUESTION_PREFIXES.get(language, [])]
    if alphabet:
        out += [(f"{seed} {ch}", "alphabet") for ch in ALPHABETS.get(language, "")]
    return out


def _relevant(keyword: str, seed_stems: set[str]) -> bool:
    """Keeps suggestions that share at least one content word with the seed."""
    return not seed_stems or bool(seed_stems & set(tokenize(keyword, drop_stopwords=True)))


async def research(
    seeds: dict[str, str],
    base_url: str,
    *,
    alphabet: bool = True,
    deep: bool = False,
    deep_top: int = 15,
    client: httpx.AsyncClient | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[list[Keyword], int]:
    """Expand ``{language: seed}``; returns keywords (most popular first) and the error count."""
    own = client is None
    client = client or httpx.AsyncClient(headers={"User-Agent": "ContentFetch keyword research"})
    ac = Autocomplete(base_url, client)
    found: dict[tuple[str, str], Keyword] = {}
    done = 0
    try:

        async def run(tasks: list[tuple[str, str, str]]) -> None:
            nonlocal done
            total = len(tasks)

            async def one(q: str, lang: str, label: str) -> None:
                nonlocal done
                suggestions = await ac.suggest(q, lang)
                stems = seed_stems[lang]
                typed = _normalize(q)
                for pos, s in enumerate(suggestions, start=1):
                    k = _normalize(s)
                    if not k or not _relevant(k, stems):
                        continue
                    # "чому <seed> …" just completes the odd phrase we typed: not a real query.
                    if label == "question" and k.startswith(typed):
                        continue
                    kw = found.setdefault((lang, k), Keyword(keyword=k, language=lang))
                    kw.hits += 1
                    kw.best_position = min(kw.best_position, pos)
                    kw.popularity += max(0.0, 11 - pos) / 10
                    if label not in kw.sources:
                        kw.sources.append(label)
                done += 1
                if progress:
                    progress(done, total)

            await asyncio.gather(*(one(q, lang, label) for q, lang, label in tasks))

        seed_stems = {
            lang: {s for s in tokenize(seed, drop_stopwords=True) if len(s) > 2}
            for lang, seed in seeds.items()
        }
        level1 = [
            (q, lang, label)
            for lang, seed in seeds.items()
            if seed.strip()
            for q, label in expansions(seed, lang, alphabet)
        ]
        await run(level1)
        if deep:
            done = 0
            seeds_norm = {_normalize(s) for s in seeds.values()}
            best = sorted(found.values(), key=lambda k: -k.popularity)
            level2 = [
                (k.keyword + " ", k.language, "level 2")
                for k in best
                if k.keyword not in seeds_norm
            ][:deep_top]
            await run(level2)
    finally:
        if own:
            await client.aclose()

    keywords = list(found.values())
    top = max((k.popularity for k in keywords), default=0) or 1
    for k in keywords:
        k.popularity = round(100 * k.popularity / top, 1)
        k.intent = classify_intent(k.keyword)
        k.question = bool(_QUESTION.match(k.keyword))
        k.words = len(k.keyword.split())
    keywords.sort(key=lambda k: (-k.popularity, k.best_position, k.keyword))
    cluster_keywords(keywords, {lang: _content_stems(seed) for lang, seed in seeds.items()})
    return keywords, ac.errors


def _content_stems(text: str) -> frozenset[str]:
    return frozenset(
        stem(w) for w in re.findall(r"[^\W\d_]+|\d+\w*", text.lower()) if w not in STOPWORDS
    )


def _remainder(keyword: str, seed_stems: frozenset[str]) -> str:
    """The words a keyword adds to the seed: «оскарження влк ціна» → «ціна»."""
    words = re.findall(r"[^\W_]+", keyword.lower())
    return " ".join(w for w in words if stem(w) not in seed_stems and w not in STOPWORDS)


def cluster_keywords(
    keywords: list[Keyword],
    seed_stems: dict[str, frozenset[str]] | None = None,
    threshold: float = 0.72,
) -> None:
    """Group keywords by what they add to the seed (meaning via local embeddings, else words).

    Every keyword contains the seed, so comparing whole phrases puts them all in one group;
    the added words («зразок», «до суду», «ціна») are what tells the topics apart. Greedy, in
    popularity order; a cluster is named after its most popular keyword. Keywords that add
    nothing form the "core" cluster.
    """
    if not keywords:
        return
    seed_stems = seed_stems or {}
    rests = [_remainder(k.keyword, seed_stems.get(k.language, frozenset())) for k in keywords]
    core = "(core: the seed itself)"
    todo = [(k, r) for k, r in zip(keywords, rests, strict=True) if r]
    for k, r in zip(keywords, rests, strict=True):
        if not r:
            k.cluster = core
    if not todo:
        return
    vectors = _embed([r for _, r in todo])
    if vectors is not None:
        import numpy as np

        centres: list[tuple[Keyword, Any]] = []
        for (k, _), v in zip(todo, vectors, strict=True):
            best, score = None, threshold
            for head, c in centres:
                sim = float(np.dot(v, c))
                if sim >= score:
                    best, score = head, sim
            if best is None:
                centres.append((k, v))
                k.cluster = k.keyword
            else:
                k.cluster = best.keyword
        return
    groups: list[tuple[Keyword, frozenset[str]]] = []
    for k, r in todo:
        st = _content_stems(r)
        for head, hs in groups:
            if st and hs and len(st & hs) / len(st | hs) >= 0.5:
                k.cluster = head.keyword
                break
        else:
            groups.append((k, st))
            k.cluster = k.keyword


def _embed(texts: list[str]) -> Any:
    """Normalised sentence embeddings, or ``None`` when the local model isn't available."""
    try:
        from contentfetch.config import get_config
        from contentfetch.core.rank import embeddings

        cfg = get_config()
        if not cfg.rank.use_embeddings:
            return None
        model = embeddings.get_model(cfg.rank.embedding_model)
        if model is None:
            return None
        return model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    except Exception:
        return None
