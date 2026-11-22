from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

from sqlmodel import Session

from contentfetch.config import AppConfig
from contentfetch.core.library import (
    LibraryFilters,
    facet_values,
    fts_query,
    search_library,
    zip_folder,
)
from contentfetch.core.pipeline import create_search, save_stage
from contentfetch.core.save.saver import save_articles
from contentfetch.db.models import Article, Candidate, SearchStatus


def test_fts_query_is_sanitized() -> None:
    assert fts_query("кава  помел") == '"кава"* AND "помел"*'
    assert fts_query('"cold brew" ratio') == '"cold brew" AND "ratio"*'
    assert fts_query("a) OR (NEAR*") == '"a"* AND "OR"* AND "NEAR"*'  # no FTS syntax leaks through
    assert fts_query("  ") is None


def _seed(engine, cfg: AppConfig) -> int:
    s1 = create_search(engine, primary_keyword="кава", language="uk", formats=["md"],
                       output_dir=cfg.defaults.output_dir, status=SearchStatus.READY,
                       created_at=datetime(2026, 11, 22, tzinfo=UTC))  # fmt: skip
    assert s1.id is not None
    rows = [
        (
            "Як заварити каву",
            "Помел має бути середнім, вода гаряча.",
            "uk",
            "a.ua",
            date(2026, 1, 5),
            True,
        ),
        (
            "Кава і здоров'я",
            "Дослідження показують користь кави для серця.",
            "uk",
            "b.ua",
            date(2024, 3, 1),
            True,
        ),
        (
            "Cold brew ratio",
            "Use a one to eight cold brew ratio.",
            "en",
            "c.com",
            date(2026, 6, 1),
            True,
        ),
        ("Unsaved draft", "Помел помел помел.", "uk", "d.ua", None, False),
    ]
    with Session(engine) as s:
        for i, (title, text, lang, dom, pub, selected) in enumerate(rows, 1):
            c = Candidate(search_id=s1.id, url=f"https://{dom}/{i}", normalized_url=f"{dom}/{i}")
            s.add(c)
            s.commit()
            s.add(Article(search_id=s1.id, candidate_id=c.id, url=c.url, final_url=c.url, title=title,
                          text=text, markdown=text, language=lang, domain=dom, published=pub, rank=i,
                          score=80 - i, selected=selected, word_count=10))  # fmt: skip
        s.commit()
    save_stage(engine, s1.id, cfg)
    return s1.id


def test_library_full_text_and_filters(engine, cfg: AppConfig) -> None:
    _seed(engine, cfg)
    titles = lambda **kw: [r["title"] for r in search_library(engine, LibraryFilters(**kw))]  # noqa: E731
    assert titles(query="помел") == ["Як заварити каву"]  # unsaved one excluded
    assert set(titles(query="помел", saved_only=False)) == {"Як заварити каву", "Unsaved draft"}
    assert set(titles(query="кав")) == {
        "Кава і здоров'я",
        "Як заварити каву",
    }  # Cyrillic prefix match
    assert titles(query='"cold brew"') == ["Cold brew ratio"]
    assert titles(languages=["en"]) == ["Cold brew ratio"]
    assert titles(domains=["b.ua"]) == ["Кава і здоров'я"]
    assert set(titles(published_from=date(2026, 1, 1))) == {"Як заварити каву", "Cold brew ratio"}
    hit = search_library(engine, LibraryFilters(query="серця"))[0]
    assert "**серця**" in hit["snippet"] and hit["primary_keyword"] == "кава"
    assert facet_values(engine)["languages"] == ["en", "uk"]


def test_reexport_and_zip(engine, cfg: AppConfig) -> None:
    sid = _seed(engine, cfg)
    folder = save_articles(engine, sid, cfg, formats=["html", "md"], reexport=True)
    names = sorted(p.name for p in (folder / "articles").iterdir())
    assert "001_yak-zavaryty-kavu.html" in names
    assert "001_yak-zavaryty-kavu-2.md" in names  # existing .md was not overwritten
    data = zip_folder(folder)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = zf.namelist()
    assert f"{folder.name}/index.csv" in members
    assert f"{folder.name}/articles/001_yak-zavaryty-kavu.md" in members
    assert all(m.startswith(folder.name + "/") for m in members)
    assert Path(folder).exists()
