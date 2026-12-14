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
# Commercial and local modifiers: what people add when they are ready to act.
MODIFIERS: dict[str, list[str]] = {
    "uk": ["адвокат", "юрист", "ціна", "вартість", "консультація", "онлайн", "зразок",
           "через суд", "київ", "львів", "одеса", "харків", "дніпро", "вінниця"],
    "ru": ["адвокат", "юрист", "цена", "стоимость", "консультация", "онлайн", "образец",
           "через суд", "киев", "львов", "одесса", "харьков", "днепр", "винница"],
    "en": ["lawyer", "cost", "consultation", "online", "template"],
}  # fmt: skip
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


def expansions(
    seed: str, language: str, alphabet: bool = True, modifiers: bool = False
) -> list[tuple[str, str]]:
    """(query to autocomplete, source label) for one seed."""
    seed = _normalize(seed)
    out = [(seed, "seed"), (seed + " ", "seed")]
    out += [(f"{p} {seed}", "question") for p in QUESTION_PREFIXES.get(language, [])]
    if modifiers:
        out += [(f"{seed} {m}", "modifier") for m in MODIFIERS.get(language, [])]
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
    modifiers: bool = False,
    deep: bool = False,
    deep_top: int = 15,
    client: httpx.AsyncClient | None = None,
    progress: Callable[[int, int], Any] | None = None,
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
            for q, label in expansions(seed, lang, alphabet, modifiers)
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


# --------------------------------------------------------------------------- analysis & export

INTENT_WEIGHT = {"commercial": 1.2, "informational": 1.0, "mixed": 0.9, "navigational": 0.3}


def word_order_key(keyword: str) -> tuple[str, ...]:
    """Same words in another order or case ("влк оскарження" = "оскарження влк")."""
    return tuple(sorted(tokenize(keyword, drop_stopwords=True)))


def mark_variants(rows: list[dict[str, Any]]) -> None:
    """Sets ``variant_of`` on rows that only reorder a more popular keyword's words."""
    best: dict[tuple[str, ...], dict[str, Any]] = {}
    for r in sorted(rows, key=lambda r: -float(r.get("popularity") or 0)):
        key = (r.get("language", ""), *word_order_key(r["keyword"]))
        if key in best:
            r["variant_of"] = best[key]["keyword"]
        else:
            best[key] = r
            r["variant_of"] = ""


def suggested_page(intent: str, questions: int, size: int) -> str:
    if intent == "commercial":
        return "Service / landing page"
    if intent == "navigational":
        return "Skip (brand / official site)"
    if questions >= max(2, size // 3):
        return "Article + FAQ"
    return "Article" if size > 1 else "FAQ answer / section"


def cluster_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per topic cluster: size, main keyword, popularity, difficulty, intent, page type,
    priority (popularity × ease × business value of the intent)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r.get("cluster") or r["keyword"], []).append(r)
    out = []
    for name, rs in groups.items():
        rs = sorted(rs, key=lambda r: -float(r.get("popularity") or 0))
        kds = [float(r["difficulty"]) for r in rs
               if r.get("difficulty") is not None and r["difficulty"] == r["difficulty"]]  # fmt: skip
        intents: dict[str, int] = {}
        for r in rs:
            intents[r.get("intent", "mixed")] = intents.get(r.get("intent", "mixed"), 0) + 1
        intent = max(intents, key=lambda k: (intents[k], INTENT_WEIGHT.get(k, 0)))
        if intents.get("commercial", 0) >= max(1, len(rs) // 4):
            intent = "commercial"  # a few "ціна/адвокат" queries make it a money topic
        questions = sum(1 for r in rs if r.get("question"))
        top = float(rs[0].get("popularity") or 0)
        kd = sum(kds) / len(kds) if kds else None
        ease = (100 - kd) / 100 if kd is not None else 0.5
        out.append({
            "cluster": name,
            "main_keyword": rs[0]["keyword"],
            "keywords": len(rs),
            "top_popularity": round(top, 1),
            "total_popularity": round(sum(float(r.get("popularity") or 0) for r in rs), 1),
            "avg_difficulty": round(kd, 1) if kd is not None else None,
            "intent": intent,
            "questions": questions,
            "suggested_page": suggested_page(intent, questions, len(rs)),
            "priority": round(top * ease * INTENT_WEIGHT.get(intent, 1.0), 1),
            "all_keywords": "; ".join(r["keyword"] for r in rs),
        })  # fmt: skip
    out.sort(key=lambda r: -r["priority"])
    return out


KEYWORD_COLUMNS = ["keyword", "popularity", "difficulty", "kd_label", "opportunity", "intent",
                   "question", "cluster", "variant_of", "on_our_site", "words", "language",
                   "hits", "best_position", "sources"]  # fmt: skip


def keywords_frame(rows: list[dict[str, Any]]) -> Any:
    import pandas as pd

    df = pd.DataFrame(rows)
    for c in KEYWORD_COLUMNS:
        if c not in df.columns:
            df[c] = None
    df = df[KEYWORD_COLUMNS].copy()
    df["sources"] = df["sources"].map(lambda v: ", ".join(v) if isinstance(v, list) else v)
    return df


def to_excel(rows: list[dict[str, Any]], title: str = "Keywords") -> bytes:
    """Workbook with sheets Keywords, Clusters, Questions (filters and frozen header row)."""
    import io

    import pandas as pd

    kw = keywords_frame(rows)
    cl = pd.DataFrame(cluster_table(rows))
    qs = kw[kw["question"] == True]  # noqa: E712
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in (("Keywords", kw), ("Clusters", cl), ("Questions", qs)):
            df.to_excel(xw, sheet_name=name, index=False)
            ws = xw.sheets[name]
            ws.freeze_panes = "A2"
            if ws.max_row > 1:
                ws.auto_filter.ref = ws.dimensions
            for col in ws.columns:
                width = max(len(str(c.value or "")) for c in col[:200])
                ws.column_dimensions[col[0].column_letter].width = min(60, max(10, width + 2))
    return buf.getvalue()


def saved_keywords(engine: Any, topic: str, limit: int = 400) -> list[dict[str, Any]]:
    """Keywords from every Keyword Research run, closest to ``topic`` first.

    One row per keyword (the latest run wins): {"keyword", "popularity", "difficulty",
    "kd_label", "related"} — related = the number of the topic's words it shares.
    """
    from sqlmodel import Session, col, select

    from contentfetch.core.rank.text import tokenize
    from contentfetch.db.models import KeywordResearch

    with Session(engine) as s:
        runs = list(s.exec(select(KeywordResearch).order_by(col(KeywordResearch.id))))
    rows: dict[str, dict[str, Any]] = {}
    for run in runs:
        for r in run.keywords or []:
            kw = str(r.get("keyword") or "").strip()
            if kw:
                rows[kw.lower()] = r
    words = set(tokenize(topic, drop_stopwords=True))
    out = [
        {"keyword": r["keyword"], "popularity": r.get("popularity") or 0,
         "difficulty": r.get("difficulty"), "kd_label": r.get("kd_label") or "",
         "related": len(words & set(tokenize(r["keyword"], drop_stopwords=True)))}
        for r in rows.values()
    ]  # fmt: skip
    out.sort(key=lambda r: (-r["related"], -r["popularity"]))
    return out[:limit]
