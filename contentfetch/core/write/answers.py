"""Answers from the gathered pages: the few passages that answer the reader's question.

The prompt never gets whole articles. Every page is cut into short passages, each passage is
compared with the query and its sub-questions (the SEO keys, Search Console queries), and only
the best answers go to Claude, without repeats and within one word limit for all sources.
"""

from __future__ import annotations

import re
from typing import Any

from contentfetch.config import RankConfig
from contentfetch.core.rank import embeddings
from contentfetch.core.rank.text import query_terms, tokenize
from contentfetch.core.write.brief import Brief, Fact, OutlineItem, Source

_PASSAGE_WORDS = 55
_PER_SOURCE = 4
_MIN_SEMANTIC = 0.45  # MiniLM cosine: below this a passage is about something else
_MIN_LEXICAL = 0.34
_BELOW_BEST = 0.17  # passages scoring this much below the best one are left out
_SAME = 0.82  # two passages closer than this say the same thing
_SAME_FIGURES = 0.6  # … and than this when the second has no new numbers
_NUMBER = re.compile(r"\d+(?:[ \u00a0]\d{3})*")
_RU_ONLY = re.compile(r"[ыэъё]", re.I)

_SENT = re.compile(
    r"(?<=[.!?…])(?<!\bст\.)(?<!\bч\.)(?<!\bп\.)(?<!\bпп\.)(?<!\bр\.)(?<!\bім\.)(?<!\bгрн\.)\s+(?=[«\"(]?[А-ЯІЇЄҐЁA-Z\d])"
)
# What makes a passage an answer: a condition, an action, a deadline, a document, a body.
_ANSWER = re.compile(
    r"\bякщо\b|\bесли\b|протягом|в течение|\bстрок|\bсрок|\d+\s*(?:дн|днів|дней|місяц|месяц|грн)|"
    r"подати|подать|подається|звернутися|обратиться|оскаржит|обжаловать|має право|имеет право|"
    r"необхідно|потрібно|необходимо|нужно|\bслід\b|зобовʼязан|зобов'язан|обязан|"
    r"\bсуд\w*\s+(?:скас|визн|зазнач|дійш|отмен|призн|указ)|верховн\w+ суд|докази|документ",
    re.I,
)
_NOISE = re.compile(
    r"зателефонуйте|телефонуйте|позвоните|запишіться|запишитесь|залиште заявку|оставьте заявку|"
    r"підпис(?:уйтесь|атися)|подпис(?:ывайтесь|аться)|наш\w* (?:компані|адвокат|юрист|фахівц|"
    r"компани|специалист)|безкоштовн\w+ консультац|бесплатн\w+ консультац|читайте також|"
    r"читайте также|cookie|©|\+380|telegram|фото:|джерело:|источник:|раніше ми писали|"
    r"у (?:цій|даній|наш\w+) статт|у статті нижче|в (?:этой|данной|нашей) статье|свідоцтв|"
    r"потрібна допомога|нужна помощь|\[[^\]]*\]|"
    r"ранее мы писали|нагадаємо|напомним",
    re.I,
)


def _plain(markdown: str) -> str:
    md = re.sub(r"<sup>.*?</sup>", "", markdown, flags=re.S)
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
    md = re.sub(r"\[([^\[\]]*)\]\([^)]*\)", r"\1", md)
    md = re.sub(r"<[^>\n]+>", " ", md)
    return re.sub(r"\\([\[\]*_.()#-])", r"\1", md)


def passages(src: Source) -> list[Fact]:
    """The page as short passages (whole sentences), each with the heading it stands under."""
    out: list[Fact] = []
    heading = ""
    first = False  # the next passage is the first one under its heading
    buf: list[str] = []

    def flush() -> None:
        nonlocal first
        text = " ".join(buf).strip()
        buf.clear()
        if (
            9 <= len(text.split()) <= 2 * _PASSAGE_WORDS
            and text[-1] not in "?:,;"
            and not text[0].islower()
        ):
            if text.count("«") != text.count("»") or text[0] in "‒–—*":
                return  # a piece of somebody's speech
            if first and heading.endswith("?"):  # «Ні. …» means nothing without its question
                text = f"{heading} {text}"
            first = False
            out.append(Fact(text=text, n=src.n, heading=heading))

    lines = _plain(src.markdown or src.text).splitlines()
    for line in lines:
        s = line.strip()
        h = re.match(r"^#{1,6}\s+(.+)$", s)
        if h:
            flush()
            heading, first = h.group(1).strip(" *_#"), True
            continue
        if not s or s.startswith("|") or set(s) <= set("-*_= "):
            # A list belongs to the sentence that introduces it.
            if not (buf and buf[-1].endswith(":")):
                flush()
            continue
        item = re.match(r"^(?:[-*•–]|\d{1,2}[.)])\s+(.+)$", s)
        for sent in _SENT.split(item.group(1) if item else s):
            sent = " ".join(re.sub(r"[*`]+|__", "", sent).split())
            if buf and len(" ".join([*buf, sent]).split()) > _PASSAGE_WORDS:
                flush()
            if sent:
                buf.append(sent)
    flush()
    return out


def _encode(texts: list[str], cfg: RankConfig | None) -> Any | None:
    """Normalised sentence vectors, or ``None`` when embeddings are off or not installed."""
    cfg = cfg or RankConfig()
    if not (cfg.use_embeddings and embeddings.embeddings_installed()):
        return None
    model = embeddings.get_model(cfg.embedding_model)
    if model is None:
        return None
    return model.encode(texts, normalize_embeddings=True, batch_size=64, show_progress_bar=False)


def on_topic(
    texts: list[str], queries: list[str], cfg: RankConfig | None = None, min_sim: float = 0.45
) -> list[str]:
    """``texts`` (headings, questions, terms) that are about ``queries``, order kept."""
    if not texts or not queries:
        return []
    enc = _encode([*queries, *texts], cfg)
    if enc is None:
        terms = {t for q in queries for t in query_terms([q])}
        return [t for t in texts if terms & set(tokenize(t))]
    sims = (enc[len(queries) :] @ enc[: len(queries)].T).max(axis=1)
    return [t for t, x in zip(texts, sims, strict=True) if float(x) >= min_sim]


def focus_brief(
    brief: Brief, queries: list[str], max_words: int = 700, cfg: RankConfig | None = None
) -> Brief:
    """Keep in the brief only what answers ``queries``: short answers, near questions, subtopics."""
    queries = [q for q in dict.fromkeys([brief.keyword, *queries]) if q.strip()]
    brief.answers = find_answers(queries, brief.sources, max_words, cfg)
    asked = [q for q, _ in brief.questions]
    heads = [i.heading for i in [*brief.outline, *brief.gaps]]
    near = set(on_topic([*asked, *heads], queries, cfg))
    if not any(_RU_ONLY.search(q) for q in queries):  # Russian headings are no use in Ukrainian
        ru = {s.n for s in brief.sources if s.language == "ru"}
        near -= {q for q, n in brief.questions if n in ru}
        near -= {i.heading for i in [*brief.outline, *brief.gaps] if set(i.sources) <= ru}
        near = {x for x in near if not _RU_ONLY.search(x)}

    def keep(items: list[OutlineItem], limit: int) -> list[OutlineItem]:
        return [i for i in items if i.heading in near and i.heading not in asked][:limit]

    brief.questions = [q for q in brief.questions if q[0] in near][:8]
    brief.outline, brief.gaps = keep(brief.outline, 10), keep(brief.gaps, 6)
    brief.lsi_phrases = on_topic(brief.lsi_phrases, queries, cfg, 0.4)[:15]
    return brief


def find_answers(
    queries: list[str],
    sources: list[Source],
    max_words: int = 700,
    cfg: RankConfig | None = None,
) -> list[Fact]:
    """The passages that best answer ``queries`` (main query first), at most ``max_words``."""
    queries = [q.strip() for q in dict.fromkeys(queries) if q.strip()]
    if not queries or max_words <= 0:
        return []
    cands: list[Fact] = []
    seen: set[str] = set()
    for src in sources:
        for p in passages(src):
            key = " ".join(tokenize(p.text))
            useful = _ANSWER.search(p.text) and not _NOISE.search(p.text)
            if key not in seen and useful:
                seen.add(key)
                cands.append(p)
    if not cands:
        return []

    term_sets = [set(query_terms([q])) for q in queries]
    lexical = []
    for p in cands:
        toks = set(tokenize(f"{p.heading} {p.text}"))
        lexical.append(max((len(t & toks) / len(t) for t in term_sets if t), default=0.0))

    vectors = None
    enc = _encode([*queries, *(f"{p.heading}. {p.text}" for p in cands)], cfg)
    if enc is not None:
        vectors = enc[len(queries) :]
        sims = vectors @ enc[: len(queries)].T  # passages × queries
    ranked: list[int] = []
    for i, p in enumerate(cands):
        if vectors is not None:
            best = float(sims[i].max())
            if best < _MIN_SEMANTIC or lexical[i] == 0:
                continue
            # The main query counts too: a sub-question alone may lead away from the topic.
            p.score = 0.55 * best + 0.25 * float(sims[i][0]) + 0.2 * lexical[i]
        else:
            if lexical[i] < _MIN_LEXICAL:
                continue
            p.score = lexical[i]
        p.score += 0.04 * min(3, len({m.lower() for m in _ANSWER.findall(p.text)}))
        ranked.append(i)
    ranked.sort(key=lambda i: -cands[i].score)
    ranked = [i for i in ranked if cands[i].score >= cands[ranked[0]].score - _BELOW_BEST]

    chosen: list[int] = []
    per_source: dict[int, int] = {}
    figures: set[str] = set()
    words = 0
    for i in ranked:
        p = cands[i]
        size = len(p.text.split())
        if per_source.get(p.n, 0) >= _PER_SOURCE or words + size > max_words:
            continue
        if vectors is not None:
            # The same figures in other words («17 000 грн і рік без прав») are a repeat too.
            nums = set(_NUMBER.findall(p.text))
            limit = _SAME_FIGURES if nums and nums <= figures else _SAME
            if any(float(vectors[i] @ vectors[j]) > limit for j in chosen):
                continue
        else:
            a = set(tokenize(p.text))
            others = (set(tokenize(cands[j].text)) for j in chosen)
            if any(len(a & b) / len(a | b) > 0.6 for b in others):
                continue
        chosen.append(i)
        figures |= set(_NUMBER.findall(p.text))
        per_source[p.n] = per_source.get(p.n, 0) + 1
        words += size
    return [cands[i] for i in chosen]
