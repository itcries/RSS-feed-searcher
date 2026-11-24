"""Content plan: one article per keyword cluster, written in the background within a cost limit."""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from sqlalchemy import func
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig, Secrets
from contentfetch.core.difficulty import opportunity
from contentfetch.core.sites import covering_page, site_pages
from contentfetch.db.models import Draft, Job, JobKind, KeywordResearch, PlanItem, Search

STATUSES = {
    "planned": "📝 Planned",
    "queued": "⏳ Queued",
    "searching": "🔎 Finding sources",
    "writing": "✍️ Writing",
    "written": "✅ Written",
    "reviewed": "👀 Reviewed",
    "published": "🌐 Published",
    "skipped": "⏭ Skipped",
    "failed": "❌ Failed",
}
CORE = "(core: the seed itself)"


def items_from_research(
    engine: Engine,
    research: KeywordResearch,
    max_items: int = 20,
    min_popularity: float = 0,
    skip_existing: bool = False,
) -> list[PlanItem]:
    """One plan item per topic cluster, best opportunity (or popularity) first. Not saved."""
    clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in research.keywords:
        clusters[row.get("cluster") or row["keyword"]].append(row)
    ours = site_pages(engine, own=True)
    with Session(engine) as s:
        planned = {p.main_keyword for p in s.exec(select(PlanItem)).all()}
    items: list[PlanItem] = []
    for name, rows in clusters.items():
        rows.sort(key=lambda r: -float(r.get("popularity") or 0))
        main = next((r for r in rows if r["keyword"] == name), rows[0])
        if name == CORE:
            main = rows[0]
        if main["keyword"] in planned or float(main.get("popularity") or 0) < min_popularity:
            continue
        kd = main.get("difficulty")
        kd = None if kd is None or kd != kd else float(kd)  # NaN → None
        pop = max(float(r.get("popularity") or 0) for r in rows)
        existing = covering_page(main["keyword"], ours)
        if existing and skip_existing:
            continue
        items.append(
            PlanItem(
                research_id=research.id,
                language=main.get("language", "uk"),
                main_keyword=main["keyword"],
                keywords=[r["keyword"] for r in rows[:10]],
                popularity=pop,
                difficulty=kd,
                opportunity=opportunity(pop, kd) if kd is not None else None,
                existing_url=existing.url if existing else "",
            )
        )
    items.sort(key=lambda i: -(i.opportunity if i.opportunity is not None else i.popularity * 0.6))
    return items[:max_items]


def add_items(engine: Engine, items: list[PlanItem]) -> int:
    with Session(engine) as s:
        start = (s.exec(select(func.max(PlanItem.priority))).one() or 0) + 1
        for i, item in enumerate(items):
            item.priority = start + i
            s.add(item)
        s.commit()
    return len(items)


def list_items(engine: Engine) -> list[PlanItem]:
    with Session(engine) as s:
        return list(s.exec(select(PlanItem).order_by(col(PlanItem.priority))).all())


def set_status(engine: Engine, item_id: int, status: str, error: str = "", **fields: Any) -> None:
    with Session(engine) as s:
        item = s.get(PlanItem, item_id)
        if item is None:
            return
        item.status, item.error = status, error
        for k, v in fields.items():
            setattr(item, k, v)
        s.add(item)
        s.commit()


def write_next(engine: Engine, cfg: AppConfig, item_ids: list[int], cost_limit: float) -> int:
    """Queue background jobs (search → write) for these items, sharing one cost limit."""
    from contentfetch.core.jobs.queue import enqueue
    from contentfetch.core.pipeline import create_search

    batch = uuid.uuid4().hex[:8]
    d = cfg.defaults
    n = 0
    for item_id in item_ids:
        with Session(engine) as s:
            item = s.get(PlanItem, item_id)
        if item is None or item.status not in ("planned", "failed", "skipped"):
            continue
        search = create_search(
            engine,
            primary_keyword=item.main_keyword,
            custom_queries=list(dict.fromkeys([item.main_keyword, *item.keywords]))[:8],
            only_custom_queries=True,
            language=item.language,
            languages=[item.language],
            ukrainian_only=d.ukrainian_sites_only,
            region=d.region,
            max_articles=10,
            date_filter=d.date_filter,
            min_words=d.min_words,
            formats=list(d.formats),
            output_dir=d.output_dir,
            auto_save=False,
            provider=cfg.search.provider,
        )
        assert search.id is not None
        set_status(engine, item_id, "queued", search_id=search.id, batch=batch)
        enqueue(engine, search.id, JobKind.PLAN,
                {"plan_item_id": item_id, "batch": batch, "cost_limit": cost_limit})  # fmt: skip
        n += 1
    return n


def batch_cost(engine: Engine, batch: str) -> float:
    with Session(engine) as s:
        ids = [i.id for i in s.exec(select(PlanItem).where(PlanItem.batch == batch)).all()]
        if not ids:
            return 0.0
        return float(
            sum(d.cost_usd for d in s.exec(select(Draft).where(col(Draft.plan_item_id).in_(ids))))
        )


async def run_plan_job(
    engine: Engine,
    job: Job,
    cfg: AppConfig,
    secrets: Secrets,
    should_stop: Callable[[], bool],
    run_search: Callable[..., Any],
) -> None:
    """Search for sources (normal pipeline), then write the draft with Claude."""
    from contentfetch.core.write.claude import WriterError
    from contentfetch.core.write.service import best_sources, write_draft

    item_id = int(job.payload["plan_item_id"])
    batch = str(job.payload.get("batch", ""))
    limit = float(job.payload.get("cost_limit", cfg.site.batch_cost_limit))
    with Session(engine) as s:
        item = s.get(PlanItem, item_id)
    if item is None:
        return
    set_status(engine, item_id, "searching")
    try:
        await run_search(engine, job, cfg, secrets, should_stop)
    except Exception as e:
        set_status(engine, item_id, "failed", f"search: {e}")
        raise
    sources = best_sources(engine, job.search_id)
    if not sources:
        set_status(engine, item_id, "failed", "no usable sources found")
        return
    if batch and batch_cost(engine, batch) >= limit:
        set_status(engine, item_id, "skipped", f"cost limit ${limit:.2f} reached for this run")
        return
    api_key = secrets.get("anthropic")
    if not api_key:
        set_status(engine, item_id, "failed", "no Claude API key (Settings → Writing)")
        return
    set_status(engine, item_id, "writing")
    if cfg.site.url:  # fresh sitemap: links to articles published since the last index
        from contentfetch.core.sites import sync_site

        try:
            await sync_site(engine, cfg, cfg.site.url)
        except Exception:  # writing still works with the last index
            pass
    with Session(engine) as s:
        search = s.get(Search, job.search_id)
    assert search is not None
    try:
        draft, _ = await asyncio.to_thread(
            write_draft, engine, cfg, api_key, search, sources, item.main_keyword,
            item.language, [k for k in item.keywords if k != item.main_keyword][:8],
            plan_item_id=item_id,
        )  # fmt: skip
    except WriterError as e:
        set_status(engine, item_id, "failed", str(e))
        return
    set_status(engine, item_id, "written", draft_id=draft.id)
