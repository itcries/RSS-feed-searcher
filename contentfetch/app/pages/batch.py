"""Batch Mode: upload keyword sets → queued background searches with pause/resume/retry."""

from __future__ import annotations

from collections import Counter
from datetime import datetime

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import STATUS_LABEL
from contentfetch.config import ALL_FORMATS, FORMAT_LABELS, get_config
from contentfetch.core.jobs.batch import (
    batch_jobs,
    bulk_set,
    create_batch,
    list_batches,
    parse_batch_file,
    retry_job,
)
from contentfetch.core.jobs.queue import set_job_status
from contentfetch.db.models import Job, JobStatus, Search

cfg = get_config()
d = cfg.defaults

st.title("🗂️ Batch Mode")
st.caption(
    "Run many searches unattended. They run one after another in the background, "
    "keep going if you close the browser, and resume after a restart."
)

with st.expander("➕ New batch", expanded=not list_batches(engine())):
    st.markdown(
        "**TXT**: one search per line: `primary keyword | secondary 1, secondary 2` "
        "(lines starting with `#` are ignored).  \n"
        "**CSV**: a `primary` column, plus optional `secondary`, `languages` (e.g. `uk ru`), "
        "`keyword_ru` / `keyword_uk` (the keyword in that language), `queries` (your own search "
        "queries separated by `;`), `only_queries`, `ukrainian_only`, `region`, "
        "`max_articles`, `date_filter`, `min_words`, `include_domains`, `blocked_domains`."
    )
    st.download_button(
        "Download CSV template",
        "primary,secondary,languages,keyword_ru,queries,max_articles,date_filter\n"
        'як заварити каву,"помел, пропорції",uk ru,как заварить кофе,,10,year\n'
        "електромобілі в Україні,,uk ru,электромобили в Украине,"
        '"зарядні станції для електромобілів Київ; ru: стоимость зарядки электромобиля",10,any\n'
        ',,uk ru,,"найкращі кавоварки 2026 відгуки; ru: рейтинг кофеварок 2026",10,any\n',
        file_name="batch_template.csv",
        mime="text/csv",
    )
    upload = st.file_uploader("Keyword file", type=["csv", "txt"])
    st.markdown("**Defaults** (CSV columns override them per row)")
    c1, c2, c3, c4 = st.columns(4)
    langs = list(cfg.languages)
    languages = c1.multiselect("Languages", langs, default=[x for x in d.languages if x in langs],
                               format_func=lambda k: cfg.languages[k])  # fmt: skip
    max_articles = c2.number_input("Articles per search", 1, 500, min(d.max_articles, 10))
    min_words = c3.number_input("Min words", 0, 20_000, d.min_words, step=50)
    date_filter = c4.selectbox("Published", ["any", "year", "month", "week"])
    ukrainian_only = st.checkbox("Ukrainian sites only", value=d.ukrainian_sites_only)
    formats = st.multiselect("Save as", list(ALL_FORMATS), default=list(d.formats),
                             format_func=lambda f: FORMAT_LABELS[f])  # fmt: skip
    auto_save = st.checkbox("Save the top results automatically", value=True,
                            help="Off: each search stops at 'ready for review' and you pick articles on Results.")  # fmt: skip
    name = st.text_input("Batch name", value=f"Batch {datetime.now():%Y-%m-%d %H:%M}")

    if upload is not None:
        items, errors = parse_batch_file(upload.name, upload.getvalue())
        for e in errors:
            st.warning(e)
        if items:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "primary": i.primary,
                            "secondary": ", ".join(i.secondary),
                            **{k: v for k, v in i.overrides.items()},
                        }
                        for i in items
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )
            if st.button(f"Queue {len(items)} searches", type="primary", disabled=not formats):
                bid = create_batch(
                    engine(),
                    name.strip() or "Batch",
                    items,
                    dict(language=(languages or [d.language])[0], languages=languages or [d.language],
                         ukrainian_only=ukrainian_only, region=d.region, max_articles=int(max_articles),
                         date_filter=date_filter, min_words=int(min_words), formats=formats,
                         output_dir=d.output_dir, auto_save=auto_save, provider=cfg.search.provider),
                )  # fmt: skip
                st.session_state["open_batch"] = bid
                st.toast(f"Queued {len(items)} searches")
                st.rerun()


@st.fragment(run_every=3)
def batches_panel() -> None:
    batches = list_batches(engine())
    if not batches:
        st.info("No batches yet.")
        return
    for b in batches:
        assert b.id is not None
        rows = batch_jobs(engine(), b.id)
        counts = Counter(j.status for j, _ in rows)
        done = counts[JobStatus.DONE]
        total = len(rows) or 1
        label = (f"**{b.name}** · {done}/{len(rows)} done"
                 + "".join(f" · {counts[s]} {s}" for s in (JobStatus.RUNNING, JobStatus.QUEUED,
                                                          JobStatus.PAUSED, JobStatus.FAILED,
                                                          JobStatus.CANCELLED) if counts[s]))  # fmt: skip
        with st.expander(label, expanded=st.session_state.get("open_batch") == b.id):
            st.progress(done / total)
            a1, a2, a3, a4 = st.columns(4)
            if a1.button(
                "⏸ Pause all",
                key=f"bp-{b.id}",
                disabled=not (counts[JobStatus.QUEUED] or counts[JobStatus.RUNNING]),
            ):
                bulk_set(engine(), b.id, (JobStatus.QUEUED, JobStatus.RUNNING), JobStatus.PAUSED)
                st.rerun(scope="app")
            if a2.button("▶️ Resume", key=f"br-{b.id}", disabled=not counts[JobStatus.PAUSED]):
                bulk_set(engine(), b.id, (JobStatus.PAUSED,), JobStatus.QUEUED)
                st.rerun(scope="app")
            if a3.button(
                "🔁 Retry failed",
                key=f"bf-{b.id}",
                disabled=not (counts[JobStatus.FAILED] or counts[JobStatus.CANCELLED]),
            ):
                bulk_set(engine(), b.id, (JobStatus.FAILED, JobStatus.CANCELLED), JobStatus.QUEUED)
                st.rerun(scope="app")
            if a4.button(
                "✖ Cancel rest",
                key=f"bc-{b.id}",
                disabled=not (
                    counts[JobStatus.QUEUED]
                    or counts[JobStatus.PAUSED]
                    or counts[JobStatus.RUNNING]
                ),
            ):
                bulk_set(
                    engine(),
                    b.id,
                    (JobStatus.QUEUED, JobStatus.PAUSED, JobStatus.RUNNING),
                    JobStatus.CANCELLED,
                )
                st.rerun(scope="app")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "job": j.id,
                            "keyword": s.primary_keyword,
                            "job status": j.status,
                            "step": j.progress,
                            "search": STATUS_LABEL.get(s.status, s.status),
                            "found": s.n_found,
                            "extracted": s.n_extracted,
                            "skipped": s.n_skipped,
                            "saved": s.n_saved,
                            "tries": j.attempts,
                            "error": j.error or "",
                        }
                        for j, s in rows
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )
            failed = [
                (j, s) for j, s in rows if j.status in (JobStatus.FAILED, JobStatus.CANCELLED)
            ]
            if failed:
                st.caption("Retry one:")
                cols = st.columns(min(4, len(failed)))
                for i, (j, s) in enumerate(failed):
                    assert j.id is not None
                    if cols[i % len(cols)].button(f"🔁 {s.primary_keyword}", key=f"retry-{j.id}"):
                        retry_job(engine(), j.id)
                        st.rerun(scope="app")


st.subheader("Batches")
batches_panel()

st.subheader("All queued & running jobs")


@st.fragment(run_every=3)
def queue_panel() -> None:
    with Session(engine()) as session:
        rows = session.exec(
            select(Job, Search)
            .join(Search, col(Search.id) == col(Job.search_id))
            .where(col(Job.status).in_((JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.PAUSED)))
            .order_by(col(Job.id))
        ).all()
    if not rows:
        st.caption("The queue is empty.")
        return
    for j, srch in rows:
        assert j.id is not None
        c = st.columns([4, 2, 1, 1])
        c[0].write(f"#{j.id} · {j.kind} · {srch.primary_keyword}")
        c[1].write(f"{j.status} · {j.progress}")
        if j.status == JobStatus.PAUSED:
            if c[2].button("▶️", key=f"qr-{j.id}", help="Resume"):
                set_job_status(engine(), j.id, JobStatus.QUEUED)
                st.rerun()
        elif c[2].button("⏸", key=f"qp-{j.id}", help="Pause"):
            set_job_status(engine(), j.id, JobStatus.PAUSED)
            st.rerun()
        if c[3].button("✖", key=f"qc-{j.id}", help="Cancel"):
            set_job_status(engine(), j.id, JobStatus.CANCELLED)
            st.rerun()


queue_panel()
