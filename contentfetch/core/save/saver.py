"""Step 4: write selected articles + index files into the search folder."""

from __future__ import annotations

import logging
from datetime import UTC
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig, _expand
from contentfetch.core.save import writers
from contentfetch.core.save.filenames import slugify, unique_path
from contentfetch.core.save.index_files import render_report, write_index, write_skipped
from contentfetch.db.models import Article, Candidate, CandidateStatus, SavedFile, Search

log = logging.getLogger(__name__)

ARTICLE_FORMATS = ("md", "json", "html", "txt", "docx")
MERGED_FORMATS = ("merged_md", "merged_docx")


def folder_for(engine: Engine, search: Search, cfg: AppConfig) -> Path:
    """``<output>/<YYYY-MM-DD>_<keyword-slug>``; reuses the search's folder once assigned."""
    if search.folder_path:
        return Path(search.folder_path)
    root = _expand(search.output_dir) if search.output_dir else cfg.output_dir
    created = search.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    day = created.astimezone().strftime("%Y-%m-%d")
    slug = slugify(search.primary_keyword, 60, cfg.save.transliterate_filenames)
    base = root / f"{day}_{slug}"
    with Session(engine) as s:
        taken = {
            p for p in s.exec(select(Search.folder_path).where(Search.id != search.id)).all() if p
        }
    folder, i = base, 1
    while folder.exists() or str(folder) in taken:
        i += 1
        folder = base.with_name(f"{base.name}_{i}")
    return folder


def to_data(a: Article) -> writers.ArticleData:
    return writers.ArticleData(
        number=a.file_number or 0,
        title=a.title,
        url=a.final_url or a.url,
        site_name=a.site_name,
        author=a.author,
        published=a.published,
        updated=a.updated,
        fetched=a.fetched_at if a.fetched_at.tzinfo else a.fetched_at.replace(tzinfo=UTC),
        language=a.language,
        word_count=a.word_count,
        relevance_score=a.score,
        keywords_matched=list(a.keywords_matched or []),
        markdown=a.markdown,
        text=a.text,
        html=a.html,
        headings=list(a.headings or []),
        links=list(a.links or []),
        image_url=a.image_url,
        canonical_url=a.canonical_url,
        domain=a.domain,
    )


def _localize_images(data: writers.ArticleData, base: Path, subdir: str, cfg: AppConfig) -> None:
    """Download the article's images and point Markdown/HTML at the local copies."""
    from contentfetch.core.save import images

    mapping = images.download_images(
        images.image_urls(data.markdown),
        base / subdir,
        cfg.fetch.user_agent,
        cfg.fetch.timeout_seconds,
    )
    if mapping:
        data.markdown = images.rewrite(data.markdown, mapping, base)
        data.html = images.rewrite(data.html, mapping, base)


def _write_article_file(data: writers.ArticleData, target: Path, fmt: str) -> None:
    if fmt == "md":
        target.write_text(writers.render_markdown(data), encoding="utf-8")
    elif fmt == "json":
        target.write_text(writers.render_json(data), encoding="utf-8")
    elif fmt == "html":
        target.write_text(writers.render_html(data), encoding="utf-8")
    elif fmt == "txt":
        target.write_text(writers.render_txt(data), encoding="utf-8")
    elif fmt == "docx":
        writers.write_docx(data, target)
    else:
        raise ValueError(f"unknown format {fmt}")


def save_articles(
    engine: Engine,
    search_id: int,
    cfg: AppConfig,
    article_ids: list[int] | None = None,
    formats: list[str] | None = None,
    reexport: bool = False,
) -> Path:
    """Save articles and refresh the index files. Returns the search folder.

    - default: every *selected*, not-yet-saved article
    - ``article_ids``: exactly these (saved ones are left alone unless ``reexport``)
    - ``reexport``: write already-saved articles again in ``formats`` (Export page)

    Existing files are never overwritten: ``save.on_conflict`` adds a suffix or skips.
    """
    with Session(engine, expire_on_commit=False) as s:
        search = s.get(Search, search_id)
        if search is None:
            raise ValueError(f"search {search_id} not found")
        folder = folder_for(engine, search, cfg)
        (folder / "articles").mkdir(parents=True, exist_ok=True)
        search.folder_path = str(folder)
        s.add(search)
        s.commit()

        fmts = list(formats or search.formats or ["md"])
        q = select(Article).where(
            Article.search_id == search_id, col(Article.duplicate_of).is_(None)
        )
        all_arts = list(s.exec(q.order_by(col(Article.rank))).all())
        if reexport:
            targets = [
                a for a in all_arts if a.saved and (article_ids is None or a.id in article_ids)
            ]
        elif article_ids is not None:
            targets = [a for a in all_arts if a.id in article_ids and not a.saved]
        else:
            targets = [a for a in all_arts if a.selected and not a.saved]

        next_no = max((a.file_number or 0 for a in all_arts), default=0) + 1
        conflicts: list[str] = []
        errors: list[str] = []
        for a in targets:
            if a.file_number is None:
                a.file_number = next_no
                next_no += 1
            data = to_data(a)
            stem = f"{a.file_number:03d}_{slugify(a.title, cfg.save.max_filename_length, cfg.save.transliterate_filenames)}"
            if cfg.save.download_images and {"md", "html", "docx"} & set(fmts):
                _localize_images(data, folder / "articles", f"{stem}_images", cfg)
            wrote_any = kept_existing = False
            for fmt in (f for f in fmts if f in ARTICLE_FORMATS):
                target = unique_path(folder / "articles" / f"{stem}.{fmt}", cfg.save.on_conflict)
                if target is None:
                    conflicts.append(f"{stem}.{fmt} exists; skipped")
                    kept_existing = True
                    continue
                try:
                    _write_article_file(data, target, fmt)
                except Exception as e:  # one broken article must not stop the rest
                    log.exception("write failed", extra={"article_id": a.id, "format": fmt})
                    errors.append(f"#{a.id} {fmt}: {type(e).__name__}")
                    continue
                s.add(SavedFile(search_id=search_id, article_id=a.id, format=fmt, path=str(target)))
                wrote_any = True
            if wrote_any or kept_existing:
                a.saved = True
                a.selected = True
            s.add(a)
        s.commit()

        saved = [a for a in all_arts if a.saved]
        saved.sort(key=lambda a: a.file_number or 0)
        for fmt in (f for f in fmts if f in MERGED_FORMATS) if saved else ():
            title = f"{search.primary_keyword}: collected articles"
            data_list = [to_data(a) for a in saved]
            ext = "md" if fmt == "merged_md" else "docx"
            target = unique_path(folder / f"all_articles.{ext}", "suffix")
            assert target is not None
            if ext == "md":
                target.write_text(
                    writers.render_merged_markdown(title, data_list, search.created_at),
                    encoding="utf-8",
                )
            else:
                writers.write_merged_docx(title, data_list, target)
            s.add(SavedFile(search_id=search_id, article_id=None, format=fmt, path=str(target)))

        search.stats = {
            **(search.stats or {}),
            "file_conflicts": conflicts,
            "save_errors": errors,
        }
        search.n_saved = len(saved)
        s.add(search)
        s.commit()

    refresh_index_files(engine, search_id)
    return folder


def refresh_index_files(engine: Engine, search_id: int) -> None:
    """Regenerate index.csv/json, skipped.csv and search_report.md from the DB."""
    with Session(engine) as s:
        search = s.get(Search, search_id)
        if search is None or not search.folder_path:
            return
        folder = Path(search.folder_path)
        arts = s.exec(select(Article).where(Article.search_id == search_id)).all()
        files = s.exec(select(SavedFile).where(SavedFile.search_id == search_id)).all()
        cands = s.exec(select(Candidate).where(Candidate.search_id == search_id)).all()

        by_article: dict[int, list[str]] = {}
        for f in files:
            if f.article_id is not None:
                p = Path(f.path)
                rel = str(p.relative_to(folder)) if p.is_relative_to(folder) else str(p)
                by_article.setdefault(f.article_id, []).append(rel)

        rows = [
            {
                "number": a.file_number,
                "title": a.title,
                "url": a.final_url or a.url,
                "site": a.site_name or a.domain,
                "author": a.author or "",
                "published": a.published.isoformat() if a.published else "",
                "updated": a.updated.isoformat() if a.updated else "",
                "language": a.language or "",
                "word_count": a.word_count,
                "relevance_score": a.score,
                "keywords_matched": list(a.keywords_matched or []),
                "files": sorted(by_article.get(a.id or -1, [])),
            }
            for a in arts
            if a.saved
        ]
        write_index(folder, rows)

        skipped = [
            {
                "url": c.url,
                "stage": c.skip_stage or "",
                "reason": c.skip_reason or "",
                "title": c.title,
            }
            for c in cands
            if c.status == CandidateStatus.SKIPPED
        ]
        skipped += [
            {
                "url": a.final_url,
                "stage": "selection",
                "reason": f"not selected for saving (rank {a.rank}, score {a.score})",
                "title": a.title,
            }
            for a in arts
            if not a.saved and a.duplicate_of is None
        ]
        write_skipped(folder, skipped)

        counts = {
            "found": search.n_found,
            "fetched": search.n_fetched,
            "extracted": search.n_extracted,
            "skipped": search.n_skipped,
            "saved": len(rows),
        }
        report = render_report(
            search=search.model_dump()
            | {"created_at": search.created_at.isoformat(timespec="seconds")},
            counts=counts,
            stats=search.stats or {},
            skipped=skipped,
            saved=rows,
        )
        (folder / "search_report.md").write_text(report, encoding="utf-8")
