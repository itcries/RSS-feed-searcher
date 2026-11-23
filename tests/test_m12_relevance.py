"""Precise searches: specific terms ("74а"), targeted queries, Ukrainian sites outside .ua."""

from __future__ import annotations

from contentfetch.config import RankConfig
from contentfetch.core.discovery import ukrainian_page_reason
from contentfetch.core.rank.scoring import Doc, score_documents
from contentfetch.core.rank.specific import coverage, precision_queries, specific_terms

KW = "оскарження рішення влк за підставою 74а"


def test_specific_terms_and_variants() -> None:
    terms = specific_terms([KW, "наказ №402 від 2026 року", "5 порад"])
    assert [(t.number, t.suffix) for t in terms] == [("74", "а"), ("402", "")]  # no year, no "5"
    t74 = terms[:1]
    for text in ("за статтею 74 «а» Розкладу хвороб", "підпункт 74-а", "графа 74 а", "74а"):
        assert coverage(t74, text)[0] == 1.0, text
    assert coverage(t74, "Стаття 74 Розкладу хвороб")[0] == 0.5  # right article, no letter
    topic = {"влк", "оскаржен", "рішен"}
    assert coverage(t74, "Стаття 74 ВЛК: вроджені вади", topic)[0] == 0.5
    # Article 74 of some other law, far from the topic, doesn't count.
    assert coverage(t74, "Стаття 74. Звільнення від покарання та його відбування", topic)[0] == 0
    crim = "Стаття 74. Звільнення від покарання на підставі рішення суду"
    assert coverage(t74, crim, topic)[0] == 0.5  # "рішення" nearby…
    assert coverage(t74, crim, topic, title="Кримінальний кодекс України")[0] == 0  # …but off-topic
    for text in ("у 74 випадках", "1974 року", "774а", "74аб"):
        assert coverage(t74, text)[0] == 0.0, text


def test_precision_queries_target_the_term() -> None:
    qs = precision_queries(KW, "uk")
    assert qs[0] == 'оскарження рішення влк за підставою "74а"'
    assert "стаття 74 оскарження рішення влк" in qs
    assert precision_queries("як заварити каву", "uk") == []
    assert precision_queries("статья 74а влк", "ru")[1].startswith("статья 74")


def _doc(i: int, title: str, text: str) -> Doc:
    return Doc(id=i, title=title, text=text, headings=[], word_count=len(text.split()),
               published=None, updated=None, author=None, site_name=None, domain="a.ua")  # fmt: skip


def test_ranking_prefers_pages_about_the_specific_term() -> None:
    general = _doc(1, "Оскарження рішення ВЛК", "оскарження рішення влк порядок строки суд " * 60)
    exact = _doc(2, "Стаття 74 ВЛК", "оскарження рішення влк за статтею 74 «а» вроджені вади " * 30)
    article = _doc(3, "Стаття 74 Розкладу хвороб ВЛК", "стаття 74 оскарження влк " * 30)
    # Unrelated pages make the corpus realistic (BM25 needs words that aren't everywhere).
    others = [
        _doc(10 + i, f"Інше {i}", f"кава чай погода футбол новини {i} " * 40) for i in range(6)
    ]
    res = {
        r.id: r
        for r in score_documents(
            [general, exact, article, *others], [KW], RankConfig(use_embeddings=False)
        )
    }
    assert res[2].score > 1.5 * res[1].score and res[2].score > res[3].score
    assert res[3].parts["specific"] == 0.5
    assert res[1].parts["specific"] == 0 and res[2].parts["specific"] == 1
    assert "74а" in res[2].keywords_matched
    # No specific term in the keyword: nothing changes.
    plain = score_documents([general], ["оскарження рішення влк"], RankConfig(use_embeddings=False))
    assert "specific" not in plain[0].parts


def test_ukrainian_page_check_for_sites_outside_ua() -> None:
    assert ukrainian_page_reason("uk", "", "текст") is None
    ru_ua = "Консультация юриста в Киеве. Стоимость 1500 грн. Тел. +380 44 000 00 00"
    assert ukrainian_page_reason("ru", "", ru_ua) is None
    assert ukrainian_page_reason("ru", "", "Консультация юриста в Москве, цена 1500 рублей")
