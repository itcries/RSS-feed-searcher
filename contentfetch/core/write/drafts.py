"""Store drafts in the DB and as files in ``<search folder>/drafts/`` (.md + .docx)."""

from __future__ import annotations

import json
import re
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


_META = re.compile(
    r"^\s*\**\s*meta[ _-]?(title|description)\s*\**\s*:\s*\**\s*(.+?)\s*\**\s*$", re.I
)


def split_meta(markdown: str) -> tuple[str, str, str]:
    """(meta title, meta description, the article without those lines) from Claude's output."""
    title = desc = ""
    lines = markdown.strip().splitlines()
    i = 0
    while i < len(lines) and (not lines[i].strip() or _META.match(lines[i])):
        m = _META.match(lines[i])
        if m:
            if m.group(1).lower() == "title":
                title = m.group(2).strip()
            else:
                desc = m.group(2).strip()
        i += 1
    if not (title or desc):
        return "", "", markdown.strip()
    body = "\n".join(lines[i:]).strip()
    if body.startswith("---"):
        body = body[3:].strip()
    return title, desc, body


_KEY_REPORT = re.compile(
    r"^\s*(?:#+\s*)?\**\s*(?:звіт по ключах|отчет по ключам|keyword report|промпти для зображень|промпты для изображений|image prompts|дані від адвоката|данные от адвоката)",
    re.I | re.M,
)


def split_key_report(markdown: str) -> tuple[str, str]:
    """(the article, Claude's «Звіт по ключах» after it) — the report is not part of the draft."""
    m = _KEY_REPORT.search(markdown)
    if not m:
        return markdown.strip(), ""
    body = markdown[: m.start()].rstrip()
    if body.endswith("---"):
        body = body[:-3].rstrip()
    return body, markdown[m.start() :].strip()


def split_title(markdown: str) -> tuple[str, str]:
    """(title from the first ``# `` line, rest of the article)."""
    lines = markdown.strip().splitlines()
    for i, line in enumerate(lines):  # a header image may come before the H1
        if line.startswith("# "):
            return line[2:].strip(), "\n".join(lines[:i] + lines[i + 1 :]).strip()
        if line.strip() and not line.lstrip().startswith("!["):
            break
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
        f"meta_title: {q(d.meta_title)}",
        f"meta_description: {q(d.meta_description)}",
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
    if d.meta_title or d.meta_description:
        seo = doc.add_paragraph()
        seo.add_run("Meta title: ").bold = True
        seo.add_run(d.meta_title + "\n")
        seo.add_run("Meta description: ").bold = True
        seo.add_run(d.meta_description)
    doc.add_heading(title or d.keyword, level=0)
    writers._add_markdown(doc, body)
    doc.save(str(md_path.with_suffix(".docx")))
    return md_path


def save_draft(
    engine: Engine, cfg: AppConfig, search: Search, d: Draft, sources: list[Source]
) -> Draft:
    """Insert or update ``d``; refreshes title, meta, originality and the files."""
    d.markdown, _ = split_key_report(d.markdown)
    meta_title, meta_desc, body = split_meta(d.markdown)
    if meta_title or meta_desc:
        d.meta_title, d.meta_description, d.markdown = meta_title, meta_desc, body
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
