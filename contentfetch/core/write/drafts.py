"""Store drafts in the DB and as files in ``<search folder>/drafts/`` (.md + .docx)."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig
from contentfetch.core.save import writers
from contentfetch.core.save.filenames import slugify, unique_path
from contentfetch.core.save.saver import folder_for
from contentfetch.core.write.brief import Source
from contentfetch.core.write.originality import check_originality
from contentfetch.db.models import Article, Draft, Search, utcnow


def article_sources(engine: Engine, ids: list[int]) -> list[Source]:
    """Articles as numbered sources, in the order of ``ids``."""
    with Session(engine) as s:
        rows = {a.id: a for a in s.exec(select(Article).where(col(Article.id).in_(ids))).all()}
    out: list[Source] = []
    for i in ids:
        a = rows.get(i)
        if a is None:
            continue
        out.append(
            Source(
                n=len(out) + 1,
                title=a.title,
                url=a.final_url or a.url,
                domain=a.domain,
                site_name=a.site_name,
                language=a.language,
                published=a.published,
                word_count=a.word_count,
                markdown=a.markdown or a.text,
                text=a.text,
                headings=list(a.headings or []),
            )
        )
    return out


def split_title(markdown: str) -> tuple[str, str]:
    """(title from the first ``# `` line, rest of the article)."""
    lines = markdown.strip().splitlines()
    if lines and lines[0].startswith("# "):
        return lines[0][2:].strip(), "\n".join(lines[1:]).strip()
    return "", markdown.strip()


def recheck(draft: Draft, sources: list[Source], limit: float) -> None:
    report = check_originality(
        draft.markdown, [(s.n, s.title, s.url, s.text) for s in sources], limit
    )
    draft.originality = report.to_dict()


def _front_matter(d: Draft, sources: list[Source]) -> str:
    q = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    o = d.originality or {}
    lines = [
        "---",
        f"title: {q(d.title)}",
        f"keyword: {q(d.keyword)}",
        f"language: {d.language}",
        f"template: {q(d.template)}",
        f"model: {d.model}",
        f"created: {d.created_at.astimezone().isoformat(timespec='seconds')}",
        f"originality_max_overlap_percent: {o.get('max_percent', '')}",
        f"originality_verdict: {o.get('verdict', '')}",
        "sources:",
        *[f"  - {q(s.url)}" for s in sources],
        *(
            ["research_pages:", *[f"  - {q(p.get('url', ''))}" for p in d.found_pages]]
            if d.found_pages
            else []
        ),
        "---",
        "",
    ]
    return "\n".join(lines)


def write_files(
    engine: Engine, cfg: AppConfig, search: Search, d: Draft, sources: list[Source]
) -> Path:
    """(Re)write the draft's .md and .docx; returns the .md path."""
    folder = folder_for(engine, search, cfg)
    if not search.folder_path:
        with Session(engine) as s:
            row = s.get(Search, search.id)
            if row is not None:
                row.folder_path = str(folder)
                s.add(row)
                s.commit()
    drafts = folder / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    if d.path and Path(d.path).parent == drafts:
        md_path = Path(d.path)  # overwrite own file on edits
    else:
        name = slugify(d.title or d.keyword, cfg.save.max_filename_length,
                       cfg.save.transliterate_filenames)  # fmt: skip
        md_path = unique_path(drafts / f"{name}.md", "suffix") or drafts / f"{name}.md"
    md_path.write_text(_front_matter(d, sources) + d.markdown.strip() + "\n", encoding="utf-8")
    from docx import Document

    doc = Document()
    title, body = split_title(d.markdown)
    doc.core_properties.title = (title or d.keyword)[:250]
    doc.add_heading(title or d.keyword, level=0)
    writers._add_markdown(doc, body)
    doc.save(str(md_path.with_suffix(".docx")))
    return md_path


def save_draft(
    engine: Engine, cfg: AppConfig, search: Search, d: Draft, sources: list[Source]
) -> Draft:
    """Insert or update ``d``; refreshes title, originality and the files."""
    title, _ = split_title(d.markdown)
    d.title = title or d.title or d.keyword
    recheck(d, sources, cfg.writer.max_overlap_percent)
    d.updated_at = utcnow()
    d.path = str(write_files(engine, cfg, search, d, sources))
    with Session(engine) as s:
        merged = s.merge(d)
        s.commit()
        s.refresh(merged)
        return merged


def list_drafts(engine: Engine, search_id: int) -> list[Draft]:
    with Session(engine) as s:
        return list(
            s.exec(
                select(Draft).where(Draft.search_id == search_id).order_by(col(Draft.id).desc())
            ).all()
        )


def delete_draft(engine: Engine, draft_id: int) -> None:
    """Remove the draft from the app; its files stay on disk."""
    with Session(engine) as s:
        d = s.get(Draft, draft_id)
        if d is not None:
            s.delete(d)
            s.commit()
