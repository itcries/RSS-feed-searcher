"""Page cache backed by the ``PageCache`` table."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, delete

from contentfetch.core.urls import normalize_url
from contentfetch.db.models import PageCache


class PageCacheStore:
    def __init__(self, engine: Engine, max_age_days: int) -> None:
        self.engine = engine
        self.max_age = timedelta(days=max_age_days)

    def get(self, url: str) -> PageCache | None:
        """Cached response for ``url`` if younger than ``cache_days``."""
        if self.max_age.total_seconds() <= 0:
            return None
        with Session(self.engine) as s:
            row = s.get(PageCache, normalize_url(url))
        if row is None:
            return None
        fetched = row.fetched_at if row.fetched_at.tzinfo else row.fetched_at.replace(tzinfo=UTC)
        if datetime.now(UTC) - fetched > self.max_age:
            return None
        return row

    def put(self, url: str, final_url: str, status: int, content_type: str, body: bytes) -> None:
        with Session(self.engine) as s:
            s.merge(
                PageCache(
                    url=normalize_url(url),
                    final_url=final_url,
                    status_code=status,
                    content_type=content_type,
                    body=body,
                    fetched_at=datetime.now(UTC),
                )
            )
            s.commit()

    def purge_expired(self) -> int:
        cutoff = datetime.now(UTC) - self.max_age
        with Session(self.engine) as s:
            res = s.exec(delete(PageCache).where(col(PageCache.fetched_at) < cutoff))
            s.commit()
            return int(res.rowcount or 0)
