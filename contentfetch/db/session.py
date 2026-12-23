"""Engine/session helpers. SQLite in WAL mode, safe for the UI + worker thread."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from contentfetch.db import models  # noqa: F401  (registers tables)

_engines: dict[str, Engine] = {}
_lock = threading.Lock()

# FTS5 index over articles (external content table, kept in sync by triggers).
_FTS_SQL = [
    """CREATE VIRTUAL TABLE IF NOT EXISTS article_fts USING fts5(
        title, text, content='article', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
    )""",
    """CREATE TRIGGER IF NOT EXISTS article_ai AFTER INSERT ON article BEGIN
        INSERT INTO article_fts(rowid, title, text) VALUES (new.id, new.title, new.text);
    END""",
    """CREATE TRIGGER IF NOT EXISTS article_ad AFTER DELETE ON article BEGIN
        INSERT INTO article_fts(article_fts, rowid, title, text)
        VALUES ('delete', old.id, old.title, old.text);
    END""",
    """CREATE TRIGGER IF NOT EXISTS article_au AFTER UPDATE OF title, text ON article BEGIN
        INSERT INTO article_fts(article_fts, rowid, title, text)
        VALUES ('delete', old.id, old.title, old.text);
        INSERT INTO article_fts(rowid, title, text) VALUES (new.id, new.title, new.text);
    END""",
]


# Columns added after the first release: (table, column, SQL definition).
# create_all() only creates missing tables, so existing databases get these via ALTER TABLE.
_ADDED_COLUMNS = [
    ("search", "languages", "JSON DEFAULT '[]'"),
    ("search", "keyword_variants", "JSON DEFAULT '{}'"),
    ("search", "write_keys", "JSON DEFAULT '{}'"),
    ("search", "ukrainian_only", "BOOLEAN NOT NULL DEFAULT 0"),
    ("article", "alternates", "JSON DEFAULT '[]'"),
    ("article", "translation_of", "INTEGER"),
    ("search", "custom_queries", "JSON DEFAULT '[]'"),
    ("search", "only_custom_queries", "BOOLEAN NOT NULL DEFAULT 0"),
    ("draft", "angle", "TEXT DEFAULT ''"),
    ("draft", "searches", "INTEGER NOT NULL DEFAULT 0"),
    ("draft", "search_queries", "JSON DEFAULT '[]'"),
    ("draft", "found_pages", "JSON DEFAULT '[]'"),
    ("draft", "meta_title", "VARCHAR NOT NULL DEFAULT ''"),
    ("draft", "meta_description", "VARCHAR NOT NULL DEFAULT ''"),
    ("draft", "revision_of", "INTEGER"),
    ("draft", "comments", "TEXT DEFAULT ''"),
    ("draft", "seo_keys", "JSON DEFAULT '[]'"),
    ("draft", "lsi", "JSON DEFAULT '[]'"),
    ("draft", "plan_item_id", "INTEGER"),
    ("draft", "status", "VARCHAR NOT NULL DEFAULT 'draft'"),
    ("draft", "fresh_checked_at", "DATETIME"),
    ("draft", "fresh_status", "VARCHAR NOT NULL DEFAULT ''"),
    ("draft", "fresh_notes", "TEXT DEFAULT ''"),
    ("draft", "published_url", "VARCHAR NOT NULL DEFAULT ''"),
    ("draft", "published_at", "DATE"),
    ("draft", "update_of", "VARCHAR NOT NULL DEFAULT ''"),
]


def _migrate(engine: Engine) -> None:
    with engine.begin() as conn:
        for table, column, ddl in _ADDED_COLUMNS:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if column not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def _on_connect(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=10000")
    cur.close()


def get_engine(db_path: Path | str) -> Engine:
    """Return (and create once) the engine for ``db_path``; ``":memory:"`` is supported."""
    key = str(db_path)
    with _lock:
        if key not in _engines:
            if key == ":memory:":
                from sqlalchemy.pool import StaticPool

                engine = create_engine(
                    "sqlite://",
                    connect_args={"check_same_thread": False},
                    poolclass=StaticPool,
                )
            else:
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
                engine = create_engine(
                    f"sqlite:///{db_path}", connect_args={"check_same_thread": False, "timeout": 30}
                )
            event.listen(engine, "connect", _on_connect)
            init_db(engine)
            _engines[key] = engine
        return _engines[key]


def init_db(engine: Engine) -> None:
    """Create tables and the FTS index (idempotent)."""
    SQLModel.metadata.create_all(engine)
    _migrate(engine)
    with engine.begin() as conn:
        for stmt in _FTS_SQL:
            conn.execute(text(stmt))


def dispose_engine(db_path: Path | str) -> None:
    """Drop a cached engine (tests)."""
    with _lock:
        eng = _engines.pop(str(db_path), None)
    if eng is not None:
        eng.dispose()


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """Session that commits on success and rolls back on error."""
    with Session(engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
