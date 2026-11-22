"""Library queries (SQLite FTS5 full-text search over articles) and ZIP export."""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

_TOKEN = re.compile(r"\w+", re.UNICODE)


def fts_query(user_query: str) -> str | None:
    """Turn free text into a safe FTS5 query: every word must match (prefix match).

    ``"exact phrase"`` in quotes is kept as a phrase. Returns ``None`` for an empty query.
    """
    parts: list[str] = []
    for phrase in re.findall(r'"([^"]+)"', user_query):
        words = _TOKEN.findall(phrase)
        if words:
            parts.append('"' + " ".join(words) + '"')
    rest = re.sub(r'"[^"]*"', " ", user_query)
    parts += [f'"{w}"*' for w in _TOKEN.findall(rest)]
    return " AND ".join(parts) or None


@dataclass
class LibraryFilters:
    query: str = ""
    keywords: list[str] | None = None  # search primary keywords
    domains: list[str] | None = None
    languages: list[str] | None = None
    published_from: date | None = None
    published_to: date | None = None
    saved_only: bool = True
    limit: int = 200


def search_library(engine: Engine, f: LibraryFilters) -> list[dict[str, Any]]:
    """Articles matching the filters, best FTS match first (or newest first without a query)."""
    where = ["a.duplicate_of IS NULL"]
    params: dict[str, Any] = {"limit": f.limit}
    if f.saved_only:
        where.append("a.saved = 1")
    for name, values, column in (
        ("kw", f.keywords, "s.primary_keyword"),
        ("dom", f.domains, "a.domain"),
        ("lang", f.languages, "a.language"),
    ):
        if values:
            keys = [f"{name}{i}" for i in range(len(values))]
            where.append(f"{column} IN ({', '.join(':' + k for k in keys)})")
            params.update(dict(zip(keys, values, strict=True)))
    if f.published_from:
        where.append("a.published >= :pfrom")
        params["pfrom"] = f.published_from.isoformat()
    if f.published_to:
        where.append("a.published <= :pto")
        params["pto"] = f.published_to.isoformat()

    q = fts_query(f.query)
    cols = """a.id, a.title, a.final_url AS url, a.domain, a.site_name, a.author, a.published,
              a.language, a.word_count, a.score, a.saved, a.search_id, s.primary_keyword,
              s.folder_path, s.created_at AS search_date"""
    if q:
        params["q"] = q
        sql = f"""
            SELECT {cols}, snippet(article_fts, 1, '**', '**', ' … ', 14) AS snippet
            FROM article_fts JOIN article a ON a.id = article_fts.rowid
            JOIN search s ON s.id = a.search_id
            WHERE article_fts MATCH :q AND {" AND ".join(where)}
            ORDER BY bm25(article_fts, 3.0, 1.0) LIMIT :limit"""
    else:
        sql = f"""
            SELECT {cols}, substr(a.text, 1, 220) AS snippet
            FROM article a JOIN search s ON s.id = a.search_id
            WHERE {" AND ".join(where)}
            ORDER BY a.id DESC LIMIT :limit"""
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def facet_values(engine: Engine) -> dict[str, list[str]]:
    """Distinct keywords, domains and languages of saved articles (for filter widgets)."""
    with engine.connect() as conn:

        def col(sql: str) -> list[str]:
            return [r[0] for r in conn.execute(text(sql)) if r[0]]

        return {
            "keywords": col(
                "SELECT DISTINCT s.primary_keyword FROM search s JOIN article a ON a.search_id=s.id "
                "WHERE a.saved=1 ORDER BY 1"
            ),
            "domains": col("SELECT DISTINCT domain FROM article WHERE saved=1 ORDER BY 1"),
            "languages": col("SELECT DISTINCT language FROM article WHERE saved=1 ORDER BY 1"),
        }


def article_files(engine: Engine, article_id: int) -> dict[str, str]:
    """{format: path} of the files saved for an article."""
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT format, path FROM savedfile WHERE article_id = :i ORDER BY id"),
            {"i": article_id},
        )
        return {r[0]: r[1] for r in rows}


def zip_folder(folder: Path) -> bytes:
    """ZIP of a search folder (the folder name is kept as the top-level directory)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(folder.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                zf.write(p, arcname=str(Path(folder.name) / p.relative_to(folder)))
    return buf.getvalue()
