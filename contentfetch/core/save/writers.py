"""Renderers for each output format: Markdown, JSON, clean HTML, TXT, DOCX, merged files."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from lxml import html as lxml_html


@dataclass
class ArticleData:
    """Plain view of an article for writers (decoupled from the DB model)."""

    number: int
    title: str
    url: str
    site_name: str | None
    author: str | None
    published: date | None
    updated: date | None
    fetched: datetime
    language: str | None
    word_count: int
    relevance_score: float
    keywords_matched: list[str]
    markdown: str
    text: str
    html: str
    headings: list[dict[str, Any]]
    links: list[dict[str, str]]
    image_url: str | None = None
    canonical_url: str | None = None
    domain: str = ""


# --------------------------------------------------------------------------- helpers


def _q(value: str | None) -> str:
    """YAML double-quoted scalar. JSON string escaping is valid YAML."""
    return json.dumps(value or "", ensure_ascii=False)


def _local_iso(dt: datetime) -> str:
    return dt.astimezone().isoformat(timespec="seconds")


def body_markdown(a: ArticleData) -> str:
    """Article body without a leading H1 that just repeats the title."""
    md = a.markdown.strip()
    first, _, rest = md.partition("\n")
    if first.startswith("# ") and first[2:].strip().casefold() == a.title.strip().casefold():
        md = rest.strip()
    return md


def demote_headings(md: str, levels: int = 1) -> str:
    return re.sub(
        r"^(#{1,6})(\s)",
        lambda m: "#" * min(6, len(m.group(1)) + levels) + m.group(2),
        md,
        flags=re.M,
    )


# --------------------------------------------------------------------------- markdown


def front_matter(a: ArticleData) -> str:
    lines = [
        "---",
        f"title: {_q(a.title)}",
        f"url: {_q(a.url)}",
        f"site_name: {_q(a.site_name)}",
        f"author: {_q(a.author)}",
        f"published: {a.published.isoformat() if a.published else 'null'}",
        f"updated: {a.updated.isoformat() if a.updated else 'null'}",
        f"fetched: {_local_iso(a.fetched)}",
        f"language: {_q(a.language)}",
        f"word_count: {a.word_count}",
        f"relevance_score: {round(a.relevance_score)}",
        f"keywords_matched: {json.dumps(a.keywords_matched, ensure_ascii=False)}",
        "---",
    ]
    return "\n".join(lines)


def render_markdown(a: ArticleData) -> str:
    return f"{front_matter(a)}\n\n# {a.title}\n\n{body_markdown(a)}\n\n---\nSource: <{a.url}>\n"


# --------------------------------------------------------------------------- json / txt


def render_json(a: ArticleData) -> str:
    data = {
        "number": a.number,
        "title": a.title,
        "url": a.url,
        "canonical_url": a.canonical_url,
        "site_name": a.site_name,
        "domain": a.domain,
        "author": a.author,
        "published": a.published.isoformat() if a.published else None,
        "updated": a.updated.isoformat() if a.updated else None,
        "fetched": _local_iso(a.fetched),
        "language": a.language,
        "word_count": a.word_count,
        "relevance_score": a.relevance_score,
        "keywords_matched": a.keywords_matched,
        "image_url": a.image_url,
        "headings": a.headings,
        "links": a.links,
        "text": a.text,
        "markdown": body_markdown(a),
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def render_txt(a: ArticleData) -> str:
    meta = " · ".join(
        x
        for x in (
            a.site_name,
            a.author,
            a.published.isoformat() if a.published else None,
        )
        if x
    )
    return (
        f"{a.title}\n{'=' * min(len(a.title), 80)}\n{meta}\n\n{a.text.strip()}\n\nSource: {a.url}\n"
    )


# --------------------------------------------------------------------------- html

_CSS = """
:root{color-scheme:light dark;--fg:#1d1d1f;--muted:#6e6e73;--bg:#fff;--rule:#e5e5ea;--link:#0b63c5}
@media (prefers-color-scheme:dark){:root{--fg:#f2f2f7;--muted:#a1a1a6;--bg:#1c1c1e;--rule:#3a3a3c;--link:#64a8ff}}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:720px;margin:0 auto;padding:40px 20px 80px}
h1{font-size:2em;line-height:1.2;margin:0 0 .4em}h2{margin-top:1.8em}h3{margin-top:1.4em}
.meta{color:var(--muted);font-size:.9em;border-bottom:1px solid var(--rule);padding-bottom:1em;margin-bottom:1.5em}
a{color:var(--link)}img{max-width:100%;height:auto}
table{border-collapse:collapse;width:100%;margin:1em 0}td,th{border:1px solid var(--rule);padding:6px 10px;text-align:left}
blockquote{margin:1em 0;padding-left:1em;border-left:3px solid var(--rule);color:var(--muted)}
pre,code{font-family:ui-monospace,Menlo,monospace;font-size:.9em}
footer{margin-top:3em;border-top:1px solid var(--rule);padding-top:1em;color:var(--muted);font-size:.9em}
"""


def _inner_body(fragment: str) -> str:
    """Article HTML without <html>/<body> wrappers or scripts."""
    if not fragment.strip():
        return ""
    try:
        tree = lxml_html.fromstring(fragment)
    except Exception:
        return html.escape(fragment)
    for bad in tree.xpath("//script|//style|//iframe|//form"):
        bad.drop_tree()
    body = tree.find(".//body")
    root = body if body is not None else tree
    parts = [lxml_html.tostring(child, encoding="unicode") for child in root]
    if root.text and root.text.strip():
        parts.insert(0, html.escape(root.text))
    out = "".join(parts) if parts else lxml_html.tostring(root, encoding="unicode")
    # Drop a leading <h1> that repeats the title (we print our own).
    return re.sub(r"^\s*<h1[^>]*>.*?</h1>", "", out, count=1, flags=re.S)


def render_html(a: ArticleData) -> str:
    e = html.escape
    meta_bits = [
        f'<a href="{e(a.url)}">{e(a.site_name or a.domain or a.url)}</a>',
        e(a.author) if a.author else "",
        f"Published {a.published.isoformat()}" if a.published else "",
        f"Updated {a.updated.isoformat()}" if a.updated else "",
        f"{a.word_count} words",
    ]
    body = _inner_body(a.html) or "".join(f"<p>{e(p)}</p>" for p in a.text.split("\n") if p.strip())
    lang = e(a.language or "en")
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(a.title)}</title><style>{_CSS}</style></head>
<body><main><article>
<h1>{e(a.title)}</h1>
<p class="meta">{" · ".join(b for b in meta_bits if b)}</p>
{body}
</article>
<footer>Source: <a href="{e(a.url)}">{e(a.url)}</a> · fetched {e(_local_iso(a.fetched))}</footer>
</main></body></html>
"""


# --------------------------------------------------------------------------- docx

_MD_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)\s]+)[^)]*\)")
_MD_EMPH = re.compile(r"(\*\*|__|\*|_)(.+?)\1")


def _plain_inline(text: str) -> str:
    text = _MD_LINK.sub(
        lambda m: f"{m.group(1)} ({m.group(2)})" if m.group(1) else m.group(2), text
    )
    return _MD_EMPH.sub(r"\2", text).replace("`", "")


def _add_markdown(doc: Any, md: str, heading_offset: int = 0) -> None:
    """Very small Markdown → DOCX converter (headings, lists, tables, quotes, paragraphs)."""
    lines = md.splitlines()
    i = 0
    para: list[str] = []

    def flush() -> None:
        if para:
            doc.add_paragraph(_plain_inline(" ".join(para)))
            para.clear()

    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            flush()
        elif m := re.match(r"^(#{1,6})\s+(.*)", line):
            flush()
            doc.add_heading(
                _plain_inline(m.group(2)), level=min(9, len(m.group(1)) + heading_offset)
            )
        elif m := re.match(r"^\s*!\[([^\]]*)\]\(([^)\s]+)[^)]*\)\s*$", line):
            flush()  # image placeholder: file name and alt for the editor
            doc.add_paragraph().add_run(
                f"[Зображення: {m.group(2)} · alt: {m.group(1)}]"
            ).italic = True
        elif re.match(r"^\s*[-*+]\s+", line):
            flush()
            doc.add_paragraph(_plain_inline(re.sub(r"^\s*[-*+]\s+", "", line)), style="List Bullet")
        elif re.match(r"^\s*\d+[.)]\s+", line):
            flush()
            doc.add_paragraph(
                _plain_inline(re.sub(r"^\s*\d+[.)]\s+", "", line)), style="List Number"
            )
        elif line.lstrip().startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                ncols = max(len(r) for r in rows)
                table = doc.add_table(rows=len(rows), cols=ncols)
                table.style = "Table Grid"
                for r, row in enumerate(rows):
                    for c, cell in enumerate(row):
                        table.cell(r, c).text = _plain_inline(cell)
            continue
        elif line.startswith(">"):
            flush()
            doc.add_paragraph(_plain_inline(line.lstrip("> ")), style="Intense Quote")
        else:
            para.append(line.strip())
        i += 1
    flush()


def _docx_meta_line(a: ArticleData) -> str:
    bits = [
        a.site_name or a.domain,
        a.author,
        f"published {a.published.isoformat()}" if a.published else None,
        f"{a.word_count} words",
        f"score {round(a.relevance_score)}",
    ]
    return " · ".join(b for b in bits if b)


def write_docx(a: ArticleData, path: Path) -> None:
    from docx import Document

    doc = Document()
    doc.core_properties.title = a.title[:250]
    if a.author:
        doc.core_properties.author = a.author[:250]
    doc.add_heading(a.title, level=0)
    doc.add_paragraph(_docx_meta_line(a))
    _add_markdown(doc, body_markdown(a))
    doc.add_paragraph(f"Source: {a.url}")
    doc.save(str(path))


# --------------------------------------------------------------------------- merged


def render_merged_markdown(title: str, articles: list[ArticleData], created: datetime) -> str:
    out = [f"# {title}", "", f"_{len(articles)} articles · generated {_local_iso(created)}_", ""]
    out += ["## Contents", ""]
    out += [f"{a.number}. [{a.title}](#article-{a.number})" for a in articles]
    out.append("")
    for a in articles:
        meta = _docx_meta_line(a)
        out += [
            "---",
            "",
            f'<a id="article-{a.number}"></a>',
            "",
            f"## {a.number}. {a.title}",
            "",
            f"_{meta}_  ",
            f"Source: <{a.url}>",
            "",
            demote_headings(body_markdown(a), 2),
            "",
        ]
    return "\n".join(out).rstrip() + "\n"


def write_merged_docx(title: str, articles: list[ArticleData], path: Path) -> None:
    from docx import Document
    from docx.enum.text import WD_BREAK

    doc = Document()
    doc.core_properties.title = title[:250]
    doc.add_heading(title, level=0)
    doc.add_heading("Contents", level=1)
    for a in articles:
        doc.add_paragraph(f"{a.number}. {a.title}", style="List Number")
    for a in articles:
        doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        doc.add_heading(f"{a.number}. {a.title}", level=1)
        doc.add_paragraph(_docx_meta_line(a))
        doc.add_paragraph(f"Source: {a.url}")
        _add_markdown(doc, body_markdown(a), heading_offset=1)
    doc.save(str(path))
