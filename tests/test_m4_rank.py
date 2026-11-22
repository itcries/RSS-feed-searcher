from __future__ import annotations

from datetime import date

import pytest
from sqlmodel import Session, select

from contentfetch.config import AppConfig, RankConfig
from contentfetch.core.pipeline import create_search, rank_stage
from contentfetch.core.rank.scoring import Doc, depth, freshness, score_documents
from contentfetch.core.rank.text import query_terms, stem, tokenize
from contentfetch.db.models import Article, Candidate, SearchStatus

TODAY = date(2026, 11, 22)


def test_stemming_matches_inflections() -> None:
    assert stem("каву") == stem("кава") == stem("кави")
    assert stem("brews") == stem("brew")
    assert stem("recipes") == "recipe"
    assert query_terms(["як заварити каву"]) == [stem("заварити"), stem("каву")]
    assert "how" not in query_terms(["how to brew coffee"])
    assert tokenize("Cold-brew, coffee!") == ["cold", "brew", "coffee"]


def test_freshness_and_depth() -> None:
    assert freshness(TODAY, None, TODAY) == 1.0
    assert freshness(date(2025, 11, 22), None, TODAY) == pytest.approx(0.5, abs=0.01)
    assert freshness(None, None, TODAY) == 0.3
    assert freshness(date(2020, 1, 1), date(2026, 11, 1), TODAY) > 0.9  # updated date counts
    assert depth(3000, 10) == 1.0 and depth(0, 0) == 0.0


def _doc(i: int, title: str, text: str, **kw: object) -> Doc:
    base: dict[str, object] = dict(
        headings=[], word_count=len(text.split()), published=None, updated=None,
        author=None, site_name=None, domain=f"site{i}.test",
    )  # fmt: skip
    base.update(kw)
    return Doc(id=i, title=title, text=text, **base)  # type: ignore[arg-type]


def test_score_orders_by_relevance_and_quality() -> None:
    relevant = _doc(
        1,
        "Cold brew coffee guide",
        "cold brew coffee " * 30 + "steep grounds in cold water for twelve hours " * 40,
        headings=["Cold brew ratio", "Steeping"],
        published=date(2026, 10, 1),
        author="A",
        site_name="S",
    )
    offtopic = _doc(2, "Gardening basics", "tomatoes need sun and water " * 200)
    thin = _doc(3, "Coffee", "coffee " * 50)
    cfg = RankConfig(use_embeddings=False)
    res = {
        r.id: r
        for r in score_documents([relevant, offtopic, thin], ["cold brew coffee"], cfg, TODAY)
    }
    assert res[1].score > res[3].score > res[2].score
    assert 0 <= res[2].score <= 100 and res[1].score <= 100
    assert res[1].keywords_matched == ["cold brew coffee"] and res[2].keywords_matched == []
    assert res[1].parts["semantic"] == 0.0  # embeddings disabled -> weight dropped


def test_trusted_domain_bonus_and_cap() -> None:
    d = _doc(1, "x", "x " * 10, domain="docs.trusted.test")
    cfg = RankConfig(use_embeddings=False, trusted_domains={"trusted.test": 500})
    [r] = score_documents([d], ["x"], cfg, TODAY)
    assert r.score == 100.0 and r.parts["trusted_bonus"] == 500


def test_rank_stage_selects_top_n(engine, cfg: AppConfig) -> None:
    search = create_search(engine, primary_keyword="cold brew", max_articles=2)
    assert search.id is not None
    with Session(engine) as s:
        for i, words in enumerate([50, 400, 1500]):
            c = Candidate(
                search_id=search.id, url=f"https://s{i}.test/a", normalized_url=f"s{i}.test/a"
            )
            s.add(c)
            s.commit()
            s.add(Article(
                search_id=search.id, candidate_id=c.id, url=c.url, final_url=c.url,
                title="Cold brew" if i else "Other", text="cold brew " * words, word_count=words * 2,
            ))  # fmt: skip
        s.commit()
    rank_stage(engine, search.id, cfg)
    with Session(engine) as s:
        arts = sorted(s.exec(select(Article)).all(), key=lambda a: a.rank or 0)
        status = s.get(type(search), search.id).status  # type: ignore[union-attr]
    assert [a.rank for a in arts] == [1, 2, 3]
    assert [a.selected for a in arts] == [True, True, False]
    assert arts[0].score >= arts[1].score >= arts[2].score
    assert status == SearchStatus.READY


@pytest.mark.slow
def test_semantic_ranking_multilingual() -> None:
    """Uses the real local model if installed (skipped otherwise)."""
    from contentfetch.core.rank import embeddings

    if not embeddings.embeddings_installed():
        pytest.skip("sentence-transformers not installed")
    cfg = RankConfig(use_embeddings=True)
    if embeddings.get_model(cfg.embedding_model) is None:
        pytest.skip("model not downloaded")
    docs = [
        _doc(
            1, "Як заварити каву", "Кава заварюється гарячою водою, помел має бути середнім. " * 20
        ),
        _doc(2, "Ремонт велосипеда", "Щоб замінити ланцюг велосипеда, потрібен вижимач. " * 20),
    ]
    res = {r.id: r for r in score_documents(docs, ["how to brew coffee"], cfg, TODAY)}
    assert res[1].parts["semantic"] > res[2].parts["semantic"] + 0.2
