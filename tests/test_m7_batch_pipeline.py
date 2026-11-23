"""Batch parsing, job queue behaviour, and the full pipeline end to end (mocked network)."""

from __future__ import annotations

import csv
from pathlib import Path

import httpx
import respx
import yaml
from sqlmodel import Session, select

from contentfetch.config import AppConfig, Secrets
from contentfetch.core.jobs.batch import (
    batch_jobs,
    bulk_set,
    create_batch,
    parse_batch_file,
    retry_job,
)
from contentfetch.core.jobs.queue import enqueue, recover_interrupted, run_next_job, set_job_status
from contentfetch.core.pipeline import create_search
from contentfetch.db.models import (
    Article,
    Candidate,
    CandidateStatus,
    Job,
    JobStatus,
    Search,
    SearchStatus,
)
from tests.conftest import fixture_html

NO_KEYS = Secrets(brave_api_key=None, tavily_api_key=None, serpapi_api_key=None)

# --- batch file parsing -------------------------------------------------------------


def test_parse_txt() -> None:
    items, errors = parse_batch_file(
        "k.txt", "# comment\ncold brew | ratio, grind\n\nяк заварити каву\n | orphan\n".encode()
    )
    assert [(i.primary, i.secondary) for i in items] == [
        ("cold brew", ["ratio", "grind"]),
        ("як заварити каву", []),
    ]
    assert errors == ["line 5: empty primary keyword, skipped"]


def test_parse_csv_with_overrides_and_errors() -> None:
    data = (
        "primary;secondary;language;max_articles;date_filter;blocked_domains\n"
        "кава;помел, вода;uk;5;year;pinterest.com\n"
        "tea;;en;x;any;\n"
        "matcha;;en;3;decade;\n"
    ).encode("utf-8-sig")
    items, errors = parse_batch_file("k.csv", data)
    assert len(items) == 1
    assert items[0].primary == "кава" and items[0].secondary == ["помел", "вода"]
    assert items[0].overrides == {
        "language": "uk", "languages": ["uk"], "max_articles": 5, "date_filter": "year",
        "blocked_domains": ["pinterest.com"],
    }  # fmt: skip
    assert len(errors) == 2 and errors[0].startswith("line 3")
    assert parse_batch_file("k.csv", b"foo,bar\n1,2\n")[1] == [
        "CSV needs a 'primary' (or 'keyword') or a 'queries' column."
    ]


def test_parse_csv_languages_and_keyword_variants() -> None:
    data = "primary,languages,keyword_ru,ukrainian_only\nзаварити каву,uk ru,заварить кофе,так\n".encode()
    [item], errors = parse_batch_file("k.csv", data)
    assert not errors
    assert item.overrides == {
        "languages": ["uk", "ru"], "language": "uk",
        "keyword_variants": {"ru": "заварить кофе"}, "ukrainian_only": True,
    }  # fmt: skip


# --- queue controls ---------------------------------------------------------------------


def test_batch_create_pause_resume_retry(engine, cfg: AppConfig) -> None:
    items, _ = parse_batch_file("k.txt", b"a\nb\nc\n")
    bid = create_batch(engine, "B", items, {"language": "en", "formats": ["md"]})
    rows = batch_jobs(engine, bid)
    assert [s.primary_keyword for _, s in rows] == ["a", "b", "c"]
    assert all(j.status == JobStatus.QUEUED and s.batch_id == bid for j, s in rows)

    assert bulk_set(engine, bid, (JobStatus.QUEUED,), JobStatus.PAUSED) == 3
    assert run_next_job(engine, cfg, NO_KEYS) is False  # paused jobs are not picked up
    assert bulk_set(engine, bid, (JobStatus.PAUSED,), JobStatus.QUEUED) == 3

    job, search = rows[0]
    assert job.id is not None and search.id is not None
    set_job_status(engine, job.id, JobStatus.FAILED)
    with Session(engine) as s:
        se = s.get(Search, search.id)
        se.status = SearchStatus.FAILED  # type: ignore[union-attr]
        s.add(se)
        s.commit()
    retry_job(engine, job.id)
    with Session(engine) as s:
        assert s.get(Job, job.id).status == JobStatus.QUEUED  # type: ignore[union-attr]
        assert s.get(Search, search.id).status == SearchStatus.QUEUED  # type: ignore[union-attr]


def test_running_jobs_resume_after_restart(engine) -> None:
    search = create_search(engine, primary_keyword="x")
    assert search.id is not None
    job = enqueue(engine, search.id)
    assert job.id is not None
    set_job_status(engine, job.id, JobStatus.RUNNING)  # app "crashed" mid-job
    assert recover_interrupted(engine) == 1
    with Session(engine) as s:
        assert s.get(Job, job.id).status == JobStatus.QUEUED  # type: ignore[union-attr]


@respx.mock
def test_search_failure_is_reported(engine, cfg: AppConfig) -> None:
    respx.get("http://localhost:8888/search").mock(side_effect=httpx.ConnectError("refused"))
    search = create_search(engine, primary_keyword="x", formats=["md"])
    assert search.id is not None
    enqueue(engine, search.id)
    assert run_next_job(engine, cfg, NO_KEYS)
    with Session(engine) as s:
        job = s.exec(select(Job)).one()
        se = s.get(Search, search.id)
    assert job.status == JobStatus.FAILED and "Docker" in (job.error or "")
    assert se is not None and se.status == SearchStatus.FAILED


# --- full pipeline integration ------------------------------------------------------------

PAGES = {
    "https://example-coffee.test/cold-brew-guide": "article_en.html",
    "https://syndicated.test/cold-brew": "article_en_dup.html",
    "https://example-coffee.test/category/coffee/": "listing.html",
    "https://example-coffee.test/tip": "short.html",
    "https://cf.test/protected": "challenge.html",
    "https://ru.test/kofe": "article_ru.html",
}


@respx.mock
def test_full_pipeline_with_mocked_search_and_fixtures(engine, cfg: AppConfig) -> None:
    def searx(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("pageno", "1"))
        urls = [
            *PAGES,
            "https://www.youtube.com/watch?v=1",
            "https://example-coffee.test/cold-brew-guide?utm_source=x",
        ]
        results = [{"url": u, "title": "t", "content": "c"} for u in urls] if page == 1 else []
        return httpx.Response(200, json={"results": results})

    respx.get("http://localhost:8888/search").mock(side_effect=searx)
    for host in {u.split("/")[2] for u in PAGES}:
        respx.get(f"https://{host}/robots.txt").mock(return_value=httpx.Response(404))
    for url, fx in PAGES.items():
        respx.get(url).mock(return_value=httpx.Response(200, html=fixture_html(fx)))

    search = create_search(
        engine, primary_keyword="cold brew coffee", secondary_keywords=["ratio"], language="en",
        max_articles=5, min_words=150, formats=["md", "json"], output_dir=cfg.defaults.output_dir,
        auto_save=True,
    )  # fmt: skip
    assert search.id is not None
    enqueue(engine, search.id)
    assert run_next_job(engine, cfg, NO_KEYS)

    with Session(engine) as s:
        se = s.get(Search, search.id)
        job = s.exec(select(Job)).one()
        cands = s.exec(select(Candidate)).all()
        arts = s.exec(select(Article)).all()
    assert job.status == JobStatus.DONE, job.error
    assert se is not None and se.status == SearchStatus.DONE and se.folder_path
    assert "cold brew coffee ratio" in se.queries

    # No duplicates: tracking-param URL merged at discovery, syndicated copy caught by SimHash.
    assert len({c.normalized_url for c in cands}) == len(cands)
    assert sum(a.duplicate_of is None for a in arts) == 1
    # Every page ended extracted or skipped-with-reason.
    assert all(c.status == CandidateStatus.EXTRACTED or c.skip_reason for c in cands)

    folder = Path(se.folder_path)
    md_files = sorted((folder / "articles").glob("*.md"))
    assert [p.name for p in md_files] == [
        "001_how-to-make-cold-brew-coffee-at-home-a-complete-guide.md"
    ]
    fm = yaml.safe_load(md_files[0].read_text().split("---\n")[1])
    assert fm["title"] == "How to Make Cold Brew Coffee at Home: A Complete Guide"
    assert fm["url"] == "https://example-coffee.test/cold-brew-guide"
    assert str(fm["published"]) == "2026-03-03" and str(fm["updated"]) == "2026-10-10"
    body = md_files[0].read_text()
    assert (
        "Accept all cookies" not in body
        and "Great post" not in body
        and "ADVERTISEMENT" not in body
    )

    skipped = {
        r["url"]: r["reason"]
        for r in csv.DictReader((folder / "skipped.csv").open(encoding="utf-8-sig"))
    }
    assert "video/social" in skipped["https://www.youtube.com/watch?v=1"]
    assert "CAPTCHA" in skipped["https://cf.test/protected"]
    assert "wrong language" in skipped["https://ru.test/kofe"]
    assert "near-duplicate" in skipped["https://syndicated.test/cold-brew"]
    assert all(skipped.values())
    report = (folder / "search_report.md").read_text()
    assert "## Queries" in report and "| Saved | 1 |" in report
    assert len(list(csv.DictReader((folder / "index.csv").open(encoding="utf-8-sig")))) == 1


def test_worker_lock_single_worker_and_atomic_claim(engine, tmp_path) -> None:
    from contentfetch.core.jobs.queue import Worker, WorkerLock, _next_job, enqueue
    from contentfetch.db.models import Search

    lock = tmp_path / "worker.lock"
    a, b = WorkerLock(lock), WorkerLock(lock)
    assert a.acquire() and not b.acquire() and b.held_elsewhere()
    # The app's thread doesn't start while another worker holds the lock…
    w = Worker(engine, lock=lock).start()
    assert w.external and w.alive
    a.release()
    assert not w.alive  # …and notices when that worker is gone (app restarts its own).
    from sqlmodel import Session

    with Session(engine) as s:
        search = Search(primary_keyword="x")
        s.add(search)
        s.commit()
        s.refresh(search)
    job = enqueue(engine, search.id)
    first, second = _next_job(engine), _next_job(engine)
    assert first is not None and first.id == job.id and first.status == "running"
    assert second is None  # already claimed
