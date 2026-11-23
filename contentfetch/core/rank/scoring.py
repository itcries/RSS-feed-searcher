"""0-100 article score: BM25 + semantic + title/headings + freshness + depth + metadata."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from rank_bm25 import BM25Okapi

from contentfetch.config import RankConfig
from contentfetch.core.discovery import is_ukrainian_site
from contentfetch.core.rank import embeddings
from contentfetch.core.rank.specific import SpecificTerm, specific_terms, topic_stems
from contentfetch.core.rank.specific import coverage as specific_coverage
from contentfetch.core.rank.text import query_terms, tokenize
from contentfetch.core.urls import domain_matches

_RELEVANCE = ("bm25", "semantic", "title_headings")
_QUALITY = ("freshness", "depth", "metadata")


@dataclass
class Doc:
    """What the ranker needs to know about one article."""

    id: int
    title: str
    text: str
    headings: list[str]
    word_count: int
    published: date | None
    updated: date | None
    author: str | None
    site_name: str | None
    domain: str


@dataclass
class Scored:
    id: int
    score: float
    parts: dict[str, float]
    keywords_matched: list[str]


def freshness(published: date | None, updated: date | None, today: date) -> float:
    """1.0 today, 0.5 after a year, 0.25 after two; 0.3 when undated."""
    d = max((x for x in (published, updated) if x), default=None)
    if d is None:
        return 0.3
    age = max(0, (today - d).days)
    return float(0.5 ** (age / 365))


def depth(word_count: int, n_headings: int) -> float:
    return 0.7 * min(1.0, word_count / 1500) + 0.3 * min(1.0, n_headings / 6)


def metadata(author: str | None, has_date: bool, site_name: str | None) -> float:
    return 0.4 * bool(author) + 0.4 * has_date + 0.2 * bool(site_name)


def coverage(terms: list[str], tokens: set[str]) -> float:
    return sum(t in tokens for t in terms) / len(terms) if terms else 0.0


def keywords_matched(keywords: list[str], tokens: set[str]) -> list[str]:
    """Keywords whose content words all occur in the article."""
    out = []
    for kw in keywords:
        terms = query_terms([kw])
        if terms and all(t in tokens for t in terms):
            out.append(kw)
    return out


def _chunks(doc: Doc, words_per_chunk: int = 110, max_chunks: int = 4) -> list[str]:
    words = doc.text.split()
    lead = f"{doc.title}. " + " ".join(words[:words_per_chunk])
    rest = [
        " ".join(words[i : i + words_per_chunk])
        for i in range(
            words_per_chunk, min(len(words), words_per_chunk * max_chunks), words_per_chunk
        )
    ]
    return [lead, *rest]


def semantic_available(cfg: RankConfig) -> bool:
    return cfg.use_embeddings and embeddings.embeddings_installed()


def score_documents(
    docs: list[Doc],
    keywords: list[str],
    cfg: RankConfig,
    today: date | None = None,
    keyword_groups: list[list[str]] | None = None,
    ukrainian_domains: list[str] | None = None,
    specific_floor: float = 0.45,
) -> list[Scored]:
    """Score every doc 0-100. Missing embeddings → semantic weight dropped, rest renormalized.

    ``keyword_groups``: the same keywords written in different languages (e.g. the
    Ukrainian keyword + secondaries, and its Russian variant). Title coverage and semantic
    similarity use the best-matching group, so a Russian article isn't penalised for not
    containing the Ukrainian words. ``ukrainian_domains`` enables the Ukrainian-site bonus.
    """
    groups = [g for g in (keyword_groups or [keywords]) if g]
    # Specific terms (numbers/codes like "74а") per group. A group without any means
    # general pages are fine for it, so the best group decides.
    spec_groups: list[list[SpecificTerm]] = [specific_terms(g) for g in groups]
    topics = [topic_stems(g) for g in groups]
    use_specific = any(spec_groups)
    if not docs:
        return []
    today = today or date.today()
    toks = [tokenize(f"{d.title} {d.text}") for d in docs]

    # BM25 per keyword group (language), each normalised to its best doc, then the best group
    # per doc. A single mixed query would favour the minority language: its words are rarer
    # in the corpus, so they get a higher IDF.
    index = BM25Okapi(toks)
    bm25 = [0.0] * len(docs)
    for g in groups:
        g_terms = query_terms(g)
        if not g_terms:
            continue
        raw = index.get_scores(g_terms).tolist()
        top = max(raw) if raw else 0.0
        if top > 0:
            bm25 = [max(b, max(0.0, r) / top) for b, r in zip(bm25, raw, strict=True)]

    semantic: list[float] | None = None
    if semantic_available(cfg):
        model = embeddings.get_model(cfg.embedding_model)
        if model is not None:
            chunks = [_chunks(d) for d in docs]
            per_group = [embeddings.cosine_scores(model, " ".join(g), chunks) for g in groups]
            cos = [max(vals) for vals in zip(*per_group, strict=True)]
            # MiniLM cosine: ~0.1 unrelated, ~0.7 strongly related.
            semantic = [min(1.0, max(0.0, (c - 0.1) / 0.6)) for c in cos]

    w = cfg.weights
    weights = {
        "bm25": w.bm25,
        "semantic": w.semantic if semantic is not None else 0.0,
        "title_headings": w.title_headings,
        "freshness": w.freshness,
        "depth": w.depth,
        "metadata": w.metadata,
    }
    total_w = sum(weights.values()) or 1.0

    out: list[Scored] = []
    for i, d in enumerate(docs):
        token_set = set(toks[i])
        title_toks = set(tokenize(d.title))
        head_toks = set(tokenize(" ".join(d.headings)))
        group_terms = [query_terms(g) for g in groups]
        title_cov = max(coverage(gt, title_toks) for gt in group_terms)
        head_cov = max(coverage(gt, head_toks) for gt in group_terms)
        parts = {
            "bm25": bm25[i],
            "semantic": semantic[i] if semantic is not None else 0.0,
            "title_headings": 0.6 * title_cov + 0.4 * head_cov,
            "freshness": freshness(d.published, d.updated, today),
            "depth": depth(d.word_count, len(d.headings)),
            "metadata": metadata(d.author, bool(d.published or d.updated), d.site_name),
        }
        # Quality signals only count as far as the article is relevant: a long, fresh,
        # well-tagged page about something else must not outrank a relevant one.
        rel_w = sum(weights[k] for k in _RELEVANCE) or 1.0
        relevance = sum(weights[k] * parts[k] for k in _RELEVANCE) / rel_w
        gate = min(1.0, 2 * relevance)
        base = (
            100
            * (
                sum(weights[k] * parts[k] for k in _RELEVANCE)
                + gate * sum(weights[k] * parts[k] for k in _QUALITY)
            )
            / total_w
        )
        parts["relevance_gate"] = gate
        bonus = next(
            (float(b) for dom, b in cfg.trusted_domains.items() if domain_matches(d.domain, [dom])),
            0.0,
        )
        parts["trusted_bonus"] = bonus
        if ukrainian_domains is not None and is_ukrainian_site(
            f"https://{d.domain}/", ukrainian_domains
        ):
            parts["ukrainian_bonus"] = cfg.ukrainian_site_bonus
            bonus += cfg.ukrainian_site_bonus
        matched = keywords_matched(keywords, token_set)
        if use_specific:
            # Pages that never mention the specific term ("74а") are about the topic in
            # general: keep them, but well below pages that cover the specific thing.
            full = f"{d.title}\n{' '.join(d.headings)}\n{d.text}"
            best, found = 0.0, []
            for terms, topic in zip(spec_groups, topics, strict=True):
                cov, f = specific_coverage(terms, full, topic, f"{d.title} {' '.join(d.headings)}")
                if cov >= best:
                    best = cov
                found += f
            parts["specific"] = best
            base *= specific_floor + (1 - specific_floor) * best
            matched += [t for t in dict.fromkeys(found) if t not in matched]
        score = round(min(100.0, max(0.0, base + bonus)), 1)
        out.append(Scored(d.id, score, {k: round(v, 3) for k, v in parts.items()}, matched))
    return out
