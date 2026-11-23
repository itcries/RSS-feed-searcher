"""Results: ranked articles, include/exclude, preview, save; skipped pages; re-run stages."""

from __future__ import annotations

from collections import Counter

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import STATUS_LABEL, open_in_finder, pick_search, progress_panel
from contentfetch.core.jobs.queue import active_job_for_search, enqueue
from contentfetch.db.models import (
    Article,
    Candidate,
    CandidateStatus,
    JobKind,
    SearchStatus,
)

st.title("📊 Results")

search = pick_search("results-search")
if search is None:
    st.info("No searches yet. Start one on the **Find Sources** page.")
    st.stop()
assert search.id is not None
sid = search.id

busy = active_job_for_search(engine(), sid)
if busy is not None or search.status not in (
    SearchStatus.READY,
    SearchStatus.DONE,
    SearchStatus.FAILED,
):
    progress_panel(sid)
    if search.status not in (SearchStatus.READY, SearchStatus.DONE):
        st.info("Results appear here when ranking is finished.")

with Session(engine()) as s:
    arts = list(
        s.exec(
            select(Article)
            .where(Article.search_id == sid, col(Article.duplicate_of).is_(None))
            .order_by(col(Article.rank))
        ).all()
    )
    skipped = list(
        s.exec(
            select(Candidate).where(
                Candidate.search_id == sid, Candidate.status == CandidateStatus.SKIPPED
            )
        ).all()
    )

if arts and search.status in (SearchStatus.READY, SearchStatus.DONE):
    st.page_link(
        "views/write.py",
        label="✍️ Write an article from these results — or copy the prompt for Claude chat",
        icon="➡️",
    )

tab_articles, tab_skipped, tab_rerun = st.tabs(
    [f"Articles ({len(arts)})", f"Skipped ({len(skipped)})", "Re-run steps"]
)

# --------------------------------------------------------------------------- articles
with tab_articles:
    if not arts:
        st.write("No extracted articles yet.")
    else:
        f1, f2, f3, f4 = st.columns([3, 2, 2, 2])
        text_q = f1.text_input("Filter by title or site", key=f"tq-{sid}")
        min_score = f2.slider("Min score", 0, 100, 0, key=f"ms-{sid}")
        domains = f3.multiselect("Sites", sorted({a.domain for a in arts}), key=f"dom-{sid}")
        langs = f4.multiselect(
            "Languages", sorted({a.language or "?" for a in arts}), key=f"lang-{sid}"
        )

        visible = [
            a
            for a in arts
            if a.score >= min_score
            and (not domains or a.domain in domains)
            and (not langs or (a.language or "?") in langs)
            and (not text_q or text_q.lower() in f"{a.title} {a.domain} {a.site_name}".lower())
        ]
        df = pd.DataFrame(
            [
                {
                    "id": a.id,
                    "save": a.selected or a.saved,
                    "saved": a.saved,
                    "rank": a.rank,
                    "score": a.score,
                    "title": a.title,
                    "site": a.site_name or a.domain,
                    "words": a.word_count,
                    "published": a.published,
                    "lang": a.language,
                    "keywords": ", ".join(a.keywords_matched or []),
                    "url": a.final_url,
                }
                for a in visible
            ]
        ).set_index("id")
        n_sel = sum(a.selected and not a.saved for a in arts)
        st.caption(
            f"{len(visible)} shown · {n_sel} selected to save · {sum(a.saved for a in arts)} already saved. "
            "Click a column header to sort; tick **Save** to include an article."
        )
        edited = st.data_editor(
            df,
            key=f"editor-{sid}",
            width="stretch",
            height=min(560, 38 + 35 * max(1, len(df))),
            disabled=[c for c in df.columns if c != "save"],
            column_config={
                "save": st.column_config.CheckboxColumn("Save", width="small"),
                "saved": st.column_config.CheckboxColumn("Saved", width="small"),
                "rank": st.column_config.NumberColumn("#", width="small"),
                "score": st.column_config.ProgressColumn(
                    "Score", min_value=0, max_value=100, format="%.0f"
                ),
                "title": st.column_config.TextColumn("Title", width="large"),
                "words": st.column_config.NumberColumn("Words", format="%d"),
                "published": st.column_config.DateColumn("Published"),
                "url": st.column_config.LinkColumn("Original", display_text="open ↗"),
            },
        )

        def persist_selection() -> list[int]:
            chosen = {int(i) for i, row in edited.iterrows() if row["save"]}
            with Session(engine()) as s:
                for a in s.exec(select(Article).where(col(Article.id).in_(list(edited.index)))):
                    if not a.saved:
                        a.selected = a.id in chosen
                        s.add(a)
                s.commit()
            return sorted(chosen)

        b1, b2, b3, b4 = st.columns([2, 2, 2, 2])
        to_save = [i for i, row in edited.iterrows() if row["save"] and not row["saved"]]
        if b1.button(
            f"💾 Save selected ({len(to_save)})",
            type="primary",
            disabled=not to_save or busy is not None,
            width="stretch",
        ):
            persist_selection()
            enqueue(engine(), sid, JobKind.SAVE, {"article_ids": [int(i) for i in to_save]})
            st.toast(f"Saving {len(to_save)} articles…")
            st.rerun()
        top_n = b2.number_input("Top N", 1, 500, search.max_articles, label_visibility="collapsed")
        if b3.button(f"Select top {top_n}", width="stretch"):
            with Session(engine()) as s:
                for a in s.exec(select(Article).where(Article.search_id == sid)):
                    if not a.saved and a.duplicate_of is None:
                        a.selected = (a.rank or 10**6) <= top_n
                        s.add(a)
                s.commit()
            st.session_state.pop(f"editor-{sid}", None)
            st.rerun()
        if b4.button("Clear selection", width="stretch"):
            with Session(engine()) as s:
                for a in s.exec(
                    select(Article).where(Article.search_id == sid, col(Article.saved).is_(False))
                ):
                    a.selected = False
                    s.add(a)
                s.commit()
            st.session_state.pop(f"editor-{sid}", None)
            st.rerun()

        if search.folder_path:
            c1, c2 = st.columns([1, 4])
            if c1.button("📂 Open folder"):
                open_in_finder(search.folder_path)
            c2.code(search.folder_path, language=None)

        # ----------------------------------------------------------------- preview
        st.divider()
        st.subheader("Preview")
        options = {a.id: a for a in visible}
        if options:
            pid = st.selectbox(
                "Article",
                list(options),
                format_func=lambda i: (
                    f"#{options[i].rank} · {options[i].score:.0f} · {options[i].title}"
                ),
                key=f"preview-{sid}",
            )
            a = options[pid]
            left, right = st.columns([3, 2], gap="large")
            with left:
                st.markdown(f"### {a.title}")
                with st.container(height=620, border=True):
                    st.markdown(a.markdown)
            with right:
                st.link_button("Open original ↗", a.final_url, width="stretch")
                meta = {
                    "Site": a.site_name or a.domain,
                    "Author": a.author or "-",
                    "Published": a.published or "-",
                    "Updated": a.updated or "-",
                    "Language": a.language or "-",
                    "Words": a.word_count,
                    "Headings": len(a.headings or []),
                    "Extractor": a.extractor,
                    "Keywords matched": ", ".join(a.keywords_matched or []) or "-",
                }
                st.table(pd.DataFrame({"": [str(v) for v in meta.values()]}, index=list(meta)))
                parts = {
                    k: v
                    for k, v in (a.score_parts or {}).items()
                    if k not in ("trusted_bonus", "relevance_gate", "ukrainian_bonus")
                }
                if parts:
                    st.caption(f"Score {a.score:.0f} / 100 — components (0–1):")
                    st.bar_chart(pd.Series(parts, name="value"), horizontal=True, height=220)
                if st.toggle("Show the original page here", key=f"iframe-{sid}"):
                    st.caption(
                        "Some sites refuse to be shown inside other pages; use “Open original” then."
                    )
            if st.session_state.get(f"iframe-{sid}"):
                components.iframe(a.final_url, height=700, scrolling=True)

# --------------------------------------------------------------------------- skipped
with tab_skipped:
    if not skipped:
        st.write("Nothing skipped.")
    else:
        groups = Counter(
            (c.skip_stage or "", (c.skip_reason or "").split(" (")[0]) for c in skipped
        )
        st.dataframe(
            pd.DataFrame(
                [{"stage": k[0], "reason": k[1], "pages": n} for k, n in groups.most_common()]
            ),
            hide_index=True,
            width="stretch",
        )
        st.dataframe(
            pd.DataFrame(
                [
                    {"stage": c.skip_stage, "reason": c.skip_reason, "url": c.url, "title": c.title}
                    for c in skipped
                ]
            ),
            hide_index=True,
            width="stretch",
            column_config={"url": st.column_config.LinkColumn("URL")},
        )

# --------------------------------------------------------------------------- re-run
with tab_rerun:
    st.write(f"Status: {STATUS_LABEL.get(search.status, search.status)}")
    disabled = busy is not None
    if disabled:
        st.info("A job for this search is running; re-runs are available when it finishes.")
    r1, r2, r3 = st.columns(3)
    with r1:
        st.markdown("**Re-rank**")
        st.caption(
            "Recompute scores (e.g. after changing weights in Settings). Keeps everything else."
        )
        if st.button("Re-rank", disabled=disabled, key="rr-rank"):
            enqueue(engine(), sid, JobKind.RERUN, {"stage": "rank"})
            st.rerun()
    with r2:
        st.markdown("**Re-extract**")
        st.caption("Fetch & extract all found URLs again (uses the page cache), then rank.")
        if st.button("Re-extract", disabled=disabled, key="rr-fetch"):
            enqueue(engine(), sid, JobKind.RERUN, {"stage": "fetch"})
            st.rerun()
    with r3:
        st.markdown("**Search again**")
        st.caption(
            "Run the queries again from scratch. Replaces this search's results (saved files stay on disk)."
        )
        confirm = st.checkbox("I understand", key="rr-confirm")
        if st.button("Search again", disabled=disabled or not confirm, key="rr-disc"):
            enqueue(engine(), sid, JobKind.RERUN, {"stage": "discovery"})
            st.rerun()
