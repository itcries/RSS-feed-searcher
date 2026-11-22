from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime
from pathlib import Path

import yaml
from docx import Document
from sqlmodel import Session, select

from contentfetch.config import AppConfig
from contentfetch.core.pipeline import create_search, save_stage
from contentfetch.core.save.filenames import slugify, transliterate, unique_path
from contentfetch.core.save.writers import ArticleData, render_html, render_markdown
from contentfetch.db.models import (
    Article,
    Candidate,
    CandidateStatus,
    SavedFile,
    Search,
    SearchStatus,
)


def _data(**kw: object) -> ArticleData:
    base: dict[str, object] = dict(
        number=1, title='Кава: "найкращий" посібник', url="https://e.test/a?x=1&y=2", site_name="E: Site",
        author="O'Neil", published=date(2026, 10, 1), updated=None,
        fetched=datetime(2026, 11, 22, 13, 50, tzinfo=UTC), language="uk", word_count=1834,
        relevance_score=86.6, keywords_matched=["кава", "how: to"],
        markdown="# Кава: \"найкращий\" посібник\n\nТекст.\n\n## Розділ\n\n- пункт\n\n[лінк](https://x.test)",
        text="Текст.", html="<html><body><h1>T</h1><p>Текст.</p><script>alert(1)</script></body></html>",
        headings=[{"level": 2, "text": "Розділ"}], links=[],
    )  # fmt: skip
    base.update(kw)
    return ArticleData(**base)  # type: ignore[arg-type]


# --- filenames ---------------------------------------------------------------------------


def test_transliteration_kmu_2010_examples() -> None:
    assert transliterate("Згорани Юрій Знам'янка Щербухи Яготин Олексій") == (
        "Zghorany Yurii Znamianka Shcherbukhy Yahotyn Oleksii"
    )


def test_slugify_safe_for_macos() -> None:
    s = slugify("Як приготувати каву: поради / 2026")
    assert s == "як-приготувати-каву-поради-2026"
    assert slugify("Кава і здоров'я — «огляд»") == "кава-і-здоровя-огляд"
    assert slugify("Что такое кофе? Ёмкий обзор") == "что-такое-кофе-ёмкий-обзор"
    assert slugify("Як приготувати каву", transliterate_cyrillic=True) == "yak-pryhotuvaty-kavu"
    assert "/" not in slugify("a/b:c") and ":" not in slugify("a/b:c")
    assert len(slugify("слово " * 100, max_length=40)) <= 40
    long = slugify("word " * 100, max_length=40)
    assert len(long) <= 40 and not long.endswith("-")
    assert slugify("!!!") == "untitled"


def test_unique_path_never_overwrites(tmp_path: Path) -> None:
    p = tmp_path / "a.md"
    assert unique_path(p) == p
    p.write_text("x")
    assert unique_path(p) == tmp_path / "a-2.md"
    assert unique_path(p, "skip") is None


# --- writers -----------------------------------------------------------------------------


def test_markdown_front_matter_is_valid_yaml() -> None:
    md = render_markdown(_data())
    assert md.startswith("---\n")
    fm = yaml.safe_load(md.split("---\n")[1])
    assert fm["title"] == 'Кава: "найкращий" посібник'
    assert fm["url"] == "https://e.test/a?x=1&y=2"
    assert fm["author"] == "O'Neil"
    assert fm["published"] == date(2026, 10, 1) and fm["updated"] is None
    assert fm["relevance_score"] == 87 and fm["word_count"] == 1834
    assert fm["keywords_matched"] == ["кава", "how: to"]
    assert fm["language"] == "uk" and fm["fetched"] is not None
    body = md.split("---\n", 2)[2]
    assert body.count('# Кава: "найкращий" посібник') == 1  # title not duplicated
    assert "## Розділ" in body and "[лінк](https://x.test)" in body
    assert md.rstrip().endswith("Source: <https://e.test/a?x=1&y=2>")


def test_html_is_clean_and_escaped() -> None:
    out = render_html(_data(title="<b>x</b>"))
    assert "<script>" not in out and "&lt;b&gt;x&lt;/b&gt;" in out
    assert "<p>Текст.</p>" in out and "prefers-color-scheme" in out


# --- save stage end to end ---------------------------------------------------------------


def _seed(engine, cfg: AppConfig, formats: list[str]) -> int:
    search = create_search(
        engine, primary_keyword="Кава вдома", language="uk", formats=formats,
        output_dir=cfg.defaults.output_dir, max_articles=2, queries=["кава вдома"],
        status=SearchStatus.READY, n_found=4, n_fetched=3, n_extracted=3, n_skipped=1,
        created_at=datetime(2026, 11, 22, 12, tzinfo=UTC),
    )  # fmt: skip
    assert search.id is not None
    with Session(engine) as s:
        s.add(Candidate(search_id=search.id, url="https://bad.test/x", normalized_url="bad.test/x",
                        status=CandidateStatus.SKIPPED, skip_stage="fetch", skip_reason="disallowed by robots.txt"))  # fmt: skip
        for i, title in enumerate(["Як заварити каву", "Як заварити каву", "Третя стаття"], 1):
            c = Candidate(search_id=search.id, url=f"https://s{i}.test/a", normalized_url=f"s{i}.test/a",
                          status=CandidateStatus.EXTRACTED)  # fmt: skip
            s.add(c)
            s.commit()
            s.add(Article(
                search_id=search.id, candidate_id=c.id, url=c.url, final_url=c.url, title=title,
                text="Текст статті. " * 50, markdown="Текст статті.\n\n## Розділ\n\nЩе текст.",
                word_count=100, score=90 - i, rank=i, selected=i <= 2, language="uk", domain=f"s{i}.test",
                published=date(2026, 1, i),
            ))  # fmt: skip
        s.commit()
    return search.id


def test_save_stage_writes_folder_structure(engine, cfg: AppConfig) -> None:
    sid = _seed(engine, cfg, ["md", "json", "html", "txt", "docx", "merged_md", "merged_docx"])
    save_stage(engine, sid, cfg)

    folder = Path(cfg.defaults.output_dir) / "2026-11-22_кава-вдома"
    names = sorted(p.name for p in (folder / "articles").iterdir())
    assert names[:5] == [
        "001_як-заварити-каву.docx", "001_як-заварити-каву.html", "001_як-заварити-каву.json",
        "001_як-заварити-каву.md", "001_як-заварити-каву.txt",
    ]  # fmt: skip
    assert "002_як-заварити-каву.md" in names  # same title, different number: no clash
    assert not any(n.startswith("003") for n in names)  # not selected
    for f in (
        "index.csv",
        "index.json",
        "skipped.csv",
        "search_report.md",
        "all_articles.md",
        "all_articles.docx",
    ):
        assert (folder / f).exists(), f

    rows = list(csv.DictReader((folder / "index.csv").open(encoding="utf-8-sig")))
    assert [r["number"] for r in rows] == ["1", "2"]
    assert (
        rows[0]["title"] == "Як заварити каву"
        and "articles/001_як-заварити-каву.md" in rows[0]["files"]
    )
    assert json.loads((folder / "index.json").read_text())[0]["relevance_score"] == 89

    skipped = list(csv.DictReader((folder / "skipped.csv").open(encoding="utf-8-sig")))
    reasons = {r["url"]: r["reason"] for r in skipped}
    assert reasons["https://bad.test/x"] == "disallowed by robots.txt"
    assert reasons["https://s3.test/a"].startswith("not selected")

    report = (folder / "search_report.md").read_text()
    assert (
        "кава вдома" in report
        and "| Saved | 2 |" in report
        and "disallowed by robots.txt" in report
    )
    assert "## Contents" in (folder / "all_articles.md").read_text()
    assert (
        Document(str(folder / "articles/001_як-заварити-каву.docx")).paragraphs[0].text
        == "Як заварити каву"
    )

    with Session(engine) as s:
        assert s.get(Search, sid).status == SearchStatus.DONE  # type: ignore[union-attr]
        assert len(s.exec(select(SavedFile)).all()) == 2 * 5 + 2


def test_saving_more_later_continues_numbering_and_never_overwrites(engine, cfg: AppConfig) -> None:
    sid = _seed(engine, cfg, ["md"])
    save_stage(engine, sid, cfg)
    with Session(engine) as s:
        third = s.exec(select(Article).where(Article.title == "Третя стаття")).one()
    save_stage(engine, sid, cfg, [third.id])  # type: ignore[list-item]
    folder = Path(cfg.defaults.output_dir) / "2026-11-22_кава-вдома" / "articles"
    assert (folder / "003_третя-стаття.md").exists()

    # A second search with the same keyword on the same day gets its own folder.
    sid2 = _seed(engine, cfg, ["md"])
    save_stage(engine, sid2, cfg)
    assert (Path(cfg.defaults.output_dir) / "2026-11-22_кава-вдома_2" / "articles").exists()


def test_download_images_rewrites_links(tmp_path: Path) -> None:
    import httpx
    import respx

    from contentfetch.core.save import images

    md = "Text ![a](https://img.test/a.png) and ![b](https://img.test/b.png) ![a](https://img.test/a.png)"
    assert images.image_urls(md) == ["https://img.test/a.png", "https://img.test/b.png"]
    with respx.mock:
        respx.get("https://img.test/a.png").mock(
            return_value=httpx.Response(200, content=b"PNG", headers={"content-type": "image/png"})
        )
        respx.get("https://img.test/b.png").mock(return_value=httpx.Response(404))
        mapping = images.download_images(images.image_urls(md), tmp_path / "x_images", "UA")
    assert list(mapping) == ["https://img.test/a.png"]
    out = images.rewrite(md, mapping, tmp_path)
    assert "](x_images/a-" in out and "https://img.test/b.png" in out  # failed one stays remote
