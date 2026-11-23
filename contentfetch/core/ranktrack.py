"""Rank tracking: where our site appears for tracked keywords (through SearXNG).

SearXNG merges several engines, so positions are close to Google's but not identical;
they are good for following the trend week to week.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig
from contentfetch.core.sites import normalize_site
from contentfetch.core.urls import domain_matches, domain_of
from contentfetch.db.models import RankCheck, TrackedKeyword


async def position_of(
    client: httpx.AsyncClient, base_url: str, keyword: str, language: str, site: str, pages: int
) -> tuple[int | None, str, str]:
    """(position 1…N or None, our URL, error)."""
    host = domain_of(normalize_site(site))
    seen = 0
    for page in range(1, pages + 1):
        try:
            r = await client.get(
                base_url.rstrip("/") + "/search",
                params={
                    "q": keyword,
                    "format": "json",
                    "language": f"{language}-UA",
                    "pageno": page,
                },
                timeout=30,
            )
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            return None, "", type(e).__name__
        results = [x for x in data.get("results", []) if x.get("url")]
        if not results and data.get("unresponsive_engines"):
            return None, "", "search engines are rate-limiting; try later"
        for x in results:
            seen += 1
            if domain_matches(x["url"], [host]):
                return seen, x["url"], ""
        if not results:
            break
        await asyncio.sleep(1.0)
    return None, "", ""


async def check_all(
    engine: Engine,
    cfg: AppConfig,
    keyword_ids: list[int] | None = None,
    progress: Callable[[int, int], Any] | None = None,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Check every active tracked keyword (or ``keyword_ids``); stores one RankCheck each."""
    if not cfg.site.url:
        raise ValueError("Set your site address in Settings → Website.")
    with Session(engine) as s:
        q = select(TrackedKeyword).where(TrackedKeyword.active == True)  # noqa: E712
        if keyword_ids:
            q = q.where(col(TrackedKeyword.id).in_(keyword_ids))
        kws = list(s.exec(q).all())
    own = client is None
    client = client or httpx.AsyncClient()
    try:
        for i, kw in enumerate(kws, start=1):
            pos, url, err = await position_of(
                client, cfg.search.searxng_url, kw.keyword, kw.language, cfg.site.url,
                cfg.site.rank_pages,
            )  # fmt: skip
            assert kw.id is not None
            with Session(engine) as s:
                s.add(RankCheck(keyword_id=kw.id, position=pos, url=url, error=err))
                s.commit()
            if progress:
                progress(i, len(kws))
            await asyncio.sleep(1.5)
    finally:
        if own:
            await client.aclose()
    return len(kws)


def history(engine: Engine) -> list[dict[str, Any]]:
    """All checks with their keyword, oldest first."""
    with Session(engine) as s:
        rows = s.exec(
            select(RankCheck, TrackedKeyword)
            .where(RankCheck.keyword_id == TrackedKeyword.id)
            .order_by(col(RankCheck.checked_at))
        ).all()
    return [
        {"keyword": k.keyword, "keyword_id": k.id, "checked_at": c.checked_at,
         "position": c.position, "url": c.url, "error": c.error}
        for c, k in rows
    ]  # fmt: skip


def last_check_time(engine: Engine) -> datetime | None:
    with Session(engine) as s:
        t = s.exec(select(RankCheck.checked_at).order_by(col(RankCheck.checked_at).desc())).first()
    if t is not None and t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t


def due(engine: Engine, cfg: AppConfig, now: datetime | None = None) -> bool:
    """A weekly check is due (tracking on, site set, keywords exist, last check ≥ 7 days ago)."""
    if not (cfg.site.track_weekly and cfg.site.url):
        return False
    with Session(engine) as s:
        if s.exec(select(TrackedKeyword).where(TrackedKeyword.active == True)).first() is None:  # noqa: E712
            return False
    last = last_check_time(engine)
    now = now or datetime.now(UTC)
    return last is None or now - last >= timedelta(days=7)


def add_keywords(engine: Engine, keywords: list[str], language: str = "uk") -> int:
    with Session(engine) as s:
        have = {k.keyword for k in s.exec(select(TrackedKeyword)).all()}
        n = 0
        for kw in dict.fromkeys(k.strip().lower() for k in keywords if k.strip()):
            if kw not in have:
                s.add(TrackedKeyword(keyword=kw, language=language))
                n += 1
        s.commit()
    return n
