"""Shared Streamlit widgets: progress panel, search picker, Finder helpers."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import httpx
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.config import get_config
from contentfetch.core.jobs.queue import active_job_for_search, set_job_status
from contentfetch.db.models import Job, JobStatus, Search, SearchStatus

STATUS_LABEL: dict[str, str] = {
    SearchStatus.QUEUED: "⏳ Queued",
    SearchStatus.DISCOVERING: "🔎 Searching",
    SearchStatus.FETCHING: "⬇️ Fetching & extracting",
    SearchStatus.RANKING: "📊 Ranking",
    SearchStatus.READY: "✅ Ready for review",
    SearchStatus.SAVING: "💾 Saving",
    SearchStatus.DONE: "✅ Saved",
    SearchStatus.FAILED: "❌ Failed",
}


def search_label(s: Search) -> str:
    when = s.created_at.strftime("%Y-%m-%d %H:%M")
    langs = "+".join(s.languages or [s.language])
    return (
        f"#{s.id} · {s.primary_keyword} · {langs} · {when} · {STATUS_LABEL.get(s.status, s.status)}"
    )


def pick_search(key: str, statuses: tuple[str, ...] | None = None) -> Search | None:
    """Select box of past searches; defaults to the one started in this session."""
    with Session(engine()) as s:
        q = select(Search).order_by(col(Search.id).desc()).limit(300)
        if statuses:
            q = q.where(col(Search.status).in_(statuses))
        searches = list(s.exec(q).all())
    if not searches:
        return None
    current = st.session_state.get("current_search_id")
    ids = [x.id for x in searches]
    index = ids.index(current) if current in ids else 0
    chosen = st.selectbox("Search", searches, index=index, format_func=search_label, key=key)
    if chosen is not None:
        st.session_state["current_search_id"] = chosen.id
    return chosen


def open_in_finder(path: str | Path, reveal: bool = False) -> None:
    """Open a folder (or reveal a file) in Finder. Local app, so this runs on the user's Mac."""
    p = Path(path)
    if not p.exists():
        st.error(f"Not found: {p}")
        return
    subprocess.run(["open", "-R", str(p)] if reveal else ["open", str(p)], check=False)


@st.cache_data(ttl=20, show_spinner=False)
def searxng_ok(url: str) -> bool:
    try:
        r = httpx.get(
            f"{url.rstrip('/')}/search", params={"q": "test", "format": "json"}, timeout=3
        )
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def searxng_warning() -> None:
    cfg = get_config()
    if cfg.search.provider == "searxng" and not searxng_ok(cfg.search.searxng_url):
        st.warning(
            f"SearXNG isn't answering at {cfg.search.searxng_url}. Start Docker Desktop, then run "
            "`docker compose up -d` in the project folder (or restart with `make run`).",
            icon="⚠️",
        )


def _progress_value(s: Search) -> float:
    if s.status in (SearchStatus.READY, SearchStatus.DONE):
        return 1.0
    if s.status == SearchStatus.FETCHING and s.n_found:
        done = s.n_extracted + s.n_skipped
        return 0.1 + 0.75 * min(1.0, done / s.n_found)
    return {
        SearchStatus.QUEUED: 0.0,
        SearchStatus.DISCOVERING: 0.05,
        SearchStatus.FETCHING: 0.1,
        SearchStatus.RANKING: 0.88,
        SearchStatus.SAVING: 0.95,
    }.get(s.status, 0.0)  # type: ignore[call-overload]


def job_controls(job: Job, key: str) -> None:
    assert job.id is not None
    cols = st.columns(3)
    if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        if cols[0].button("⏸ Pause", key=f"pause-{key}-{job.id}"):
            set_job_status(engine(), job.id, JobStatus.PAUSED)
            st.rerun()
    if job.status == JobStatus.PAUSED and cols[0].button("▶️ Resume", key=f"resume-{key}-{job.id}"):
        set_job_status(engine(), job.id, JobStatus.QUEUED)
        st.rerun()
    if job.status in (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.PAUSED) and cols[1].button(
        "✖ Cancel", key=f"cancel-{key}-{job.id}"
    ):
        set_job_status(engine(), job.id, JobStatus.CANCELLED)
        st.rerun()


@st.fragment(run_every=2)
def progress_panel(search_id: int) -> None:
    """Live progress for one search (refreshes every 2 s without blocking the page)."""
    with Session(engine()) as s:
        search = s.get(Search, search_id)
    if search is None:
        return
    job = active_job_for_search(engine(), search_id)
    # When a job finishes, refresh the whole page so tables etc. show the new state.
    key = f"progress-state-{search_id}"
    state = (search.status, search.n_saved, job is None)
    prev = st.session_state.get(key)
    st.session_state[key] = state
    if prev is not None and prev != state and job is None:
        st.rerun(scope="app")
    st.markdown(
        f"**{search.primary_keyword}** · {STATUS_LABEL.get(search.status, search.status)}"
        + (f" · job {job.status}" if job and job.status == JobStatus.PAUSED else "")
    )
    st.progress(_progress_value(search))
    m = st.columns(5)
    m[0].metric("Found", search.n_found)
    m[1].metric("Fetched", search.n_fetched)
    m[2].metric("Extracted", search.n_extracted)
    m[3].metric("Skipped", search.n_skipped)
    m[4].metric("Saved", search.n_saved)
    if job is not None:
        job_controls(job, "progress")
    if search.status == SearchStatus.FAILED:
        if search.error:
            st.error(search.error)
        with Session(engine()) as s:
            last = s.exec(
                select(Job).where(Job.search_id == search_id).order_by(col(Job.id).desc())
            ).first()
        if last is not None and last.id is not None and job is None:
            if st.button("🔁 Retry", key=f"retry-{search_id}"):
                from contentfetch.core.jobs.batch import retry_job

                retry_job(engine(), last.id)
                st.rerun(scope="app")
    errors = (search.stats or {}).get("search_errors") or []
    if errors:
        with st.expander(f"{len(errors)} search request(s) failed (others continued)"):
            for e in errors:
                st.text(e)
    if search.status == SearchStatus.READY:
        if st.button("Review results →", type="primary", key=f"review-{search_id}"):
            st.session_state["current_search_id"] = search_id
            st.switch_page("views/results.py")
    if search.status == SearchStatus.DONE and search.folder_path:
        c1, c2 = st.columns([1, 3])
        if c1.button("📂 Open folder", key=f"open-{search_id}"):
            open_in_finder(search.folder_path)
        c2.code(search.folder_path, language=None)


def wait_briefly() -> None:
    """Tiny pause so a just-enqueued job is visible on the next render."""
    time.sleep(0.2)


def page_header(title: str, caption: str = "") -> None:
    """Consistent page title + one-line explanation."""
    st.title(title)
    if caption:
        st.caption(caption)


def service_health() -> dict[str, tuple[bool, str]]:
    """{name: (ok, note)} for the sidebar and the Home page."""
    from sqlmodel import func

    from contentfetch.config import get_secrets
    from contentfetch.core.jobs.queue import WorkerLock, lock_path
    from contentfetch.db.models import SitePage

    cfg = get_config()
    with Session(engine()) as s:
        pages = s.exec(select(func.count()).select_from(SitePage).where(SitePage.own == True)).one()  # noqa: E712
    worker_ok = WorkerLock(lock_path(cfg)).held_elsewhere() or True  # app thread is the fallback
    return {
        "Search engine": (searxng_ok(cfg.search.searxng_url), "SearXNG in Docker"),
        "Claude API key": (bool(get_secrets().get("anthropic")), "only for automatic writing"),
        "Your site indexed": (bool(cfg.site.url) and pages > 0,
                              f"{pages} pages" if pages else "Site & Competitors → My site"),
        "Background worker": (worker_ok, "runs searches"),
    }  # fmt: skip


def sidebar_status() -> None:
    with st.sidebar:
        st.divider()
        health = service_health()
        bad = [k for k, (ok, _) in health.items() if not ok]
        st.caption("🟢 All systems ready" if not bad else "🟠 " + " · ".join(bad) + " — see Home")
