"""Persistent job queue (rows in SQLite) and the background worker thread.

Jobs survive restarts: on startup, jobs left ``running`` go back to ``queued`` and the
pipeline resumes from what's already stored in the DB.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import update
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig, Secrets, get_secrets, load_config
from contentfetch.core import pipeline
from contentfetch.core.search import SearchError
from contentfetch.db.models import (
    Candidate,
    CandidateStatus,
    Job,
    JobKind,
    JobStatus,
    Search,
    SearchStatus,
)

log = logging.getLogger(__name__)

ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.PAUSED)


# --------------------------------------------------------------------------- queue API


def enqueue(
    engine: Engine,
    search_id: int,
    kind: str = JobKind.SEARCH,
    payload: dict[str, Any] | None = None,
    batch_id: int | None = None,
) -> Job:
    with Session(engine, expire_on_commit=False) as s:
        job = Job(kind=kind, search_id=search_id, payload=payload or {}, batch_id=batch_id)
        s.add(job)
        s.commit()
        s.refresh(job)
        return job


def set_job_status(engine: Engine, job_id: int, status: str) -> None:
    """Pause / resume (→ queued) / cancel / retry (→ queued) a job."""
    with Session(engine) as s:
        job = s.get(Job, job_id)
        if job is None:
            return
        if status == JobStatus.QUEUED:
            job.error = None
        job.status = status
        s.add(job)
        s.commit()


def active_job_for_search(engine: Engine, search_id: int) -> Job | None:
    with Session(engine) as s:
        return s.exec(
            select(Job)
            .where(Job.search_id == search_id, col(Job.status).in_(ACTIVE))
            .order_by(col(Job.id).desc())
        ).first()


def recover_interrupted(engine: Engine) -> int:
    """Jobs that were running when the app stopped go back to the queue."""
    with Session(engine) as s:
        jobs = s.exec(select(Job).where(Job.status == JobStatus.RUNNING)).all()
        for j in jobs:
            j.status = JobStatus.QUEUED
            j.progress = "resumed after restart"
            s.add(j)
        s.commit()
        return len(jobs)


def _next_job(engine: Engine) -> Job | None:
    """Claim the oldest queued job. Atomic, so two workers never take the same job."""
    with Session(engine, expire_on_commit=False) as s:
        while True:
            job = s.exec(
                select(Job).where(Job.status == JobStatus.QUEUED).order_by(col(Job.id))
            ).first()
            if job is None:
                return None
            claimed = s.exec(
                update(Job)
                .where(col(Job.id) == job.id, col(Job.status) == JobStatus.QUEUED)
                .values(
                    status=JobStatus.RUNNING,
                    attempts=Job.attempts + 1,
                    started_at=datetime.now(UTC),
                )
            )
            s.commit()
            if claimed.rowcount == 1:
                s.refresh(job)
                return job


def _finish(engine: Engine, job_id: int, status: str, error: str | None = None) -> None:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        if job is None:
            return
        # A pause/cancel requested while running wins over "done".
        if job.status in (JobStatus.PAUSED, JobStatus.CANCELLED) and status != JobStatus.FAILED:
            return
        job.status = status
        job.error = error
        job.finished_at = datetime.now(UTC)
        if status == JobStatus.DONE:
            job.progress = "done"
        s.add(job)
        s.commit()


def _progress(engine: Engine, job_id: int, text: str) -> None:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        if job is not None:
            job.progress = text
            s.add(job)
            s.commit()


# --------------------------------------------------------------------------- running a job


def _stop_check(engine: Engine, job_id: int) -> Callable[[], bool]:
    last = [0.0, False]

    def should_stop() -> bool:
        now = time.monotonic()
        if now - last[0] > 0.5:  # at most two DB reads per second
            with Session(engine) as s:
                job = s.get(Job, job_id)
                last[1] = job is None or job.status in (JobStatus.PAUSED, JobStatus.CANCELLED)
            last[0] = now
        return bool(last[1])

    return should_stop


async def run_search_job(
    engine: Engine,
    job: Job,
    cfg: AppConfig,
    secrets: Secrets,
    should_stop: Callable[[], bool],
) -> None:
    """discovery → fetch → rank (→ save when auto_save). Resumes from stored progress."""
    assert job.id is not None
    search = pipeline.get_search(engine, job.search_id)
    with Session(engine) as s:
        has_candidates = (
            s.exec(select(Candidate.id).where(Candidate.search_id == job.search_id)).first()
            is not None
        )
    if search.status in (SearchStatus.QUEUED, SearchStatus.DISCOVERING) or not has_candidates:
        _progress(engine, job.id, "searching")
        await pipeline.discovery_stage(engine, job.search_id, cfg, secrets)
    if should_stop():
        raise pipeline.StopRequested()
    _progress(engine, job.id, "fetching & extracting")
    await pipeline.fetch_stage(engine, job.search_id, cfg, should_stop)
    _progress(engine, job.id, "ranking")
    await asyncio.to_thread(pipeline.rank_stage, engine, job.search_id, cfg)
    if search.auto_save:
        _progress(engine, job.id, "saving")
        await asyncio.to_thread(pipeline.save_stage, engine, job.search_id, cfg)
    _progress(engine, job.id, "done")


def _reset_for_refetch(engine: Engine, search_id: int) -> None:
    """Re-run fetch/extract: drop articles, put fetched candidates back to NEW (cache makes it cheap)."""
    from sqlmodel import delete

    from contentfetch.db.models import Article, SavedFile

    with Session(engine) as s:
        art_ids = [a.id for a in s.exec(select(Article).where(Article.search_id == search_id))]
        if art_ids:
            s.exec(delete(SavedFile).where(col(SavedFile.article_id).in_(art_ids)))
        s.exec(delete(Article).where(col(Article.search_id) == search_id))
        for c in s.exec(select(Candidate).where(Candidate.search_id == search_id)):
            if c.status != CandidateStatus.SKIPPED or c.skip_stage != "discovery":
                c.status, c.skip_stage, c.skip_reason = CandidateStatus.NEW, None, None
                s.add(c)
        s.commit()
    pipeline.recount(engine, search_id)


async def run_job(engine: Engine, job: Job, cfg: AppConfig, secrets: Secrets) -> None:
    assert job.id is not None
    should_stop = _stop_check(engine, job.id)
    if job.kind == JobKind.SEARCH:
        await run_search_job(engine, job, cfg, secrets, should_stop)
    elif job.kind == JobKind.SAVE:
        ids = job.payload.get("article_ids")
        _progress(engine, job.id, "saving")
        await asyncio.to_thread(pipeline.save_stage, engine, job.search_id, cfg, ids)
    elif job.kind == JobKind.RERUN:
        stage = job.payload.get("stage")
        if stage == "discovery":
            pipeline.set_status(engine, job.search_id, SearchStatus.QUEUED)
            await run_search_job(engine, job, cfg, secrets, should_stop)
        elif stage == "fetch":
            _reset_for_refetch(engine, job.search_id)
            await run_search_job(engine, job, cfg, secrets, should_stop)
        elif stage == "rank":
            await asyncio.to_thread(pipeline.rank_stage, engine, job.search_id, cfg)
        elif stage == "save":
            await asyncio.to_thread(pipeline.save_stage, engine, job.search_id, cfg)
        else:
            raise ValueError(f"unknown stage {stage!r}")
    elif job.kind == JobKind.PLAN:
        from contentfetch.core.plan import run_plan_job

        await run_plan_job(engine, job, cfg, secrets, should_stop, run_search_job)
    else:
        raise ValueError(f"unknown job kind {job.kind!r}")


def run_next_job(
    engine: Engine, cfg: AppConfig | None = None, secrets: Secrets | None = None
) -> bool:
    """Run one queued job to completion. Returns False if the queue was empty."""
    job = _next_job(engine)
    if job is None:
        return False
    assert job.id is not None
    cfg = cfg or load_config()  # fresh per job: Settings may have changed
    secrets = secrets or get_secrets()
    log.info("job started", extra={"job_id": job.id, "kind": job.kind, "search_id": job.search_id})
    try:
        asyncio.run(run_job(engine, job, cfg, secrets))
    except pipeline.StopRequested:
        log.info("job paused/cancelled", extra={"job_id": job.id})
        with Session(engine) as s:
            j = s.get(Job, job.id)
            if j is not None and j.status == JobStatus.CANCELLED:
                pipeline.set_status(engine, job.search_id, SearchStatus.FAILED, "cancelled")
    except SearchError as e:
        _finish(engine, job.id, JobStatus.FAILED, str(e))
        pipeline.set_status(engine, job.search_id, SearchStatus.FAILED, str(e))
    except Exception as e:
        log.exception("job failed", extra={"job_id": job.id})
        msg = f"{type(e).__name__}: {e}"
        _finish(engine, job.id, JobStatus.FAILED, msg)
        pipeline.set_status(engine, job.search_id, SearchStatus.FAILED, msg)
    else:
        _finish(engine, job.id, JobStatus.DONE)
    return True


# --------------------------------------------------------------------------- worker thread


class WorkerLock:
    """Only one worker (thread or process) runs jobs: whoever holds this file lock."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return True

    def held_elsewhere(self) -> bool:
        """True if another process (e.g. ``contentfetch.cli worker``) holds the lock."""
        if self._fd is not None:
            return False
        if self.acquire():
            self.release()
            return False
        return True

    def release(self) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None


def lock_path(cfg: AppConfig) -> Path:
    return cfg.db_path.parent / "worker.lock"


class Worker:
    """Background thread processing the queue, one job at a time.

    ``make run`` starts a separate worker process (``python -m contentfetch.cli worker``)
    so jobs run even when no browser has the app open. Then the app's thread doesn't start
    (the lock is taken); if that process is gone, the app runs jobs itself.
    """

    def __init__(self, engine: Engine, idle_seconds: float = 1.0, lock: Path | None = None) -> None:
        self.engine = engine
        self.idle = idle_seconds
        self.lock = WorkerLock(lock) if lock else None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="contentfetch-worker", daemon=True)
        self.external = False

    def start(self) -> Worker:
        if self.lock is not None and not self.lock.acquire():
            self.external = True  # another process is the worker
            return self
        n = recover_interrupted(self.engine)
        if n:
            log.info("resuming interrupted jobs", extra={"count": n})
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    @property
    def alive(self) -> bool:
        if self.external:
            return self.lock is not None and self.lock.held_elsewhere()
        return self._thread.is_alive()

    def run_forever(self) -> None:
        """Run in the calling thread (worker process)."""
        if self.lock is not None and not self.lock.acquire():
            raise RuntimeError(f"another worker is already running ({self.lock.path})")
        n = recover_interrupted(self.engine)
        if n:
            log.info("resuming interrupted jobs", extra={"count": n})
        self._loop()

    def _loop(self) -> None:
        last_schedule = 0.0
        while not self._stop.is_set():
            try:
                worked = run_next_job(self.engine)
            except Exception:
                log.exception("worker loop error")
                worked = False
            if not worked:
                # Scheduled tasks when idle, at most once every 10 minutes.
                if time.monotonic() - last_schedule > 600:
                    last_schedule = time.monotonic()
                    try:
                        run_scheduled(self.engine)
                    except Exception:
                        log.exception("scheduled task error")
                self._stop.wait(self.idle)


def run_scheduled(engine: Engine, cfg: AppConfig | None = None) -> list[str]:
    """Weekly rank check and (if switched on) monthly legal freshness check."""
    from contentfetch.core import ranktrack
    from contentfetch.core.write import freshness

    cfg = cfg or load_config()
    done: list[str] = []
    if ranktrack.due(engine, cfg):
        n = asyncio.run(ranktrack.check_all(engine, cfg))
        log.info("weekly rank check", extra={"keywords": n})
        done.append(f"rank check ({n})")
    if cfg.site.freshness_auto:
        key = get_secrets().get("anthropic")
        for d in freshness.due_drafts(engine, cfg)[:10] if key else []:
            assert key and d.id is not None
            status, notes, cost = freshness.check_draft(cfg, key, d)
            freshness.save_result(engine, d.id, status, notes, cost)
            done.append(f"freshness #{d.id}: {status}")
    return done


def search_ids_with_active_jobs(engine: Engine) -> set[int]:
    with Session(engine) as s:
        return set(s.exec(select(Job.search_id).where(col(Job.status).in_(ACTIVE))).all())


def latest_searches(engine: Engine, limit: int = 50) -> list[Search]:
    with Session(engine) as s:
        return list(s.exec(select(Search).order_by(col(Search.id).desc()).limit(limit)).all())
