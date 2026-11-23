"""Keyword Research: real search queries from autocomplete, with popularity, intent and clusters."""

from __future__ import annotations

import asyncio
from collections import Counter

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import searxng_warning
from contentfetch.config import get_config
from contentfetch.core.jobs.queue import enqueue
from contentfetch.core.keywords import INTENT_LABELS, research
from contentfetch.core.pipeline import create_search
from contentfetch.db.models import KeywordResearch

MAX_QUERIES_PER_SEARCH = 30

st.title("🔑 Keyword Research")
st.caption(
    "Finds the queries people really type, from search-engine autocomplete (through your "
    "SearXNG): the seed, question forms (як, чи, скільки…) and the seed + each letter. "
    "Popularity is relative (how often and how high a query appears in suggestions); exact "
    "monthly volumes need a paid service."
)
cfg = get_config()
searxng_warning()

# --------------------------------------------------------------------------- new research
with st.form("kw-form"):
    c1, c2 = st.columns(2)
    seed_uk = c1.text_input("Seed phrase in Ukrainian", placeholder="оскарження влк")
    seed_ru = c2.text_input(
        "Same phrase in Russian (optional)", placeholder="обжалование ввк",
        help="No automatic translation: type how people search in Russian.",
    )  # fmt: skip
    c1, c2 = st.columns(2)
    alphabet = c1.checkbox("Letter expansion (seed + а, б, в…): many more keywords", value=True)
    deep = c2.checkbox("Second level from the best results (slower, ~1 more minute)")
    go = st.form_submit_button("🔑 Find keywords", type="primary")

if go:
    seeds = {k: v.strip() for k, v in (("uk", seed_uk), ("ru", seed_ru)) if v.strip()}
    if not seeds:
        st.error("Type a seed phrase.")
    else:
        bar = st.progress(0.0, text="Collecting suggestions…")

        def _progress(done: int, total: int) -> None:
            bar.progress(
                min(1.0, done / max(total, 1)), text=f"Collecting suggestions… {done}/{total}"
            )

        with st.spinner("Asking autocomplete (about 30–90 seconds)…"):
            keywords, errors = asyncio.run(
                research(
                    seeds, cfg.search.searxng_url, alphabet=alphabet, deep=deep, progress=_progress
                )
            )
        bar.empty()
        if not keywords:
            st.error(
                "No suggestions came back. Check that SearXNG is running and that autocomplete "
                'is on (searxng/settings.yml: `autocomplete: "google"`).'
            )
        else:
            with Session(engine(), expire_on_commit=False) as s:
                run = KeywordResearch(seeds=seeds, deep=deep, errors=errors,
                                      keywords=[k.to_dict() for k in keywords])  # fmt: skip
                s.add(run)
                s.commit()
                s.refresh(run)
            st.session_state["kw-run"] = run.id
            if errors:
                st.warning(f"{errors} suggestion requests failed; the list may be incomplete.")
            st.success(f"Found {len(keywords)} keywords.")

# --------------------------------------------------------------------------- results
with Session(engine()) as s:
    runs = list(s.exec(select(KeywordResearch).order_by(col(KeywordResearch.id).desc()).limit(100)))
if not runs:
    st.info("Type a seed phrase above, e.g. «оскарження влк» or «відстрочка для батьків».")
    st.stop()

ids = [r.id for r in runs]
current = st.session_state.get("kw-run")
run = st.selectbox(
    "Research", runs, index=ids.index(current) if current in ids else 0,
    format_func=lambda r: f"#{r.id} · {' / '.join(r.seeds.values())} · {len(r.keywords)} keywords · "
    f"{r.created_at.astimezone():%Y-%m-%d %H:%M}",
)  # fmt: skip
assert run is not None
df = pd.DataFrame(run.keywords)
if df.empty:
    st.write("No keywords in this research.")
    st.stop()

m1, m2, m3, m4 = st.columns(4)
m1.metric("Keywords", len(df))
m2.metric("Questions", int(df["question"].sum()))
m3.metric("Commercial", int((df["intent"] == "commercial").sum()))
m4.metric("Topic clusters", df["cluster"].nunique())

f1, f2, f3, f4 = st.columns([3, 3, 2, 2])
text_q = f1.text_input("Filter by words", key=f"kwq-{run.id}")
intents = f2.multiselect("Intent", list(INTENT_LABELS), format_func=lambda i: INTENT_LABELS[i],
                         key=f"kwi-{run.id}")  # fmt: skip
only_q = f3.checkbox("Questions only", key=f"kwqq-{run.id}")
min_pop = f4.slider("Min popularity", 0, 100, 0, key=f"kwp-{run.id}")
langs = sorted(df["language"].unique())
if len(langs) > 1:
    pick = st.multiselect("Language", langs, default=langs, key=f"kwl-{run.id}")
    df = df[df["language"].isin(pick)]
view = df[
    (df["popularity"] >= min_pop)
    & (df["keyword"].str.contains(text_q.strip().lower(), regex=False) if text_q.strip() else True)
    & (df["intent"].isin(intents) if intents else True)
    & (df["question"] if only_q else True)
]

tab_list, tab_clusters = st.tabs([f"Keywords ({len(view)})", "By topic cluster"])
with tab_list:
    table = view[["keyword", "popularity", "intent", "question", "cluster", "words", "language",
                  "hits", "best_position"]].copy()  # fmt: skip
    table.insert(0, "select", False)
    edited = st.data_editor(
        table, key=f"kw-table-{run.id}", hide_index=True, width="stretch", height=480,
        disabled=[c for c in table.columns if c != "select"],
        column_config={
            "select": st.column_config.CheckboxColumn("✓", width="small"),
            "keyword": st.column_config.TextColumn("Keyword", width="large"),
            "popularity": st.column_config.ProgressColumn("Popularity", min_value=0, max_value=100,
                                                         format="%.0f"),
            "intent": st.column_config.TextColumn("Intent"),
            "question": st.column_config.CheckboxColumn("Question"),
            "cluster": st.column_config.TextColumn("Topic cluster", width="medium"),
            "hits": st.column_config.NumberColumn("Seen", help="How many expansions returned it"),
            "best_position": st.column_config.NumberColumn("Best pos.",
                                                           help="Best place in a suggestion list"),
        },
    )  # fmt: skip
    selected = [str(k) for k in edited.loc[edited["select"], "keyword"]]

with tab_clusters:
    sizes = Counter(view["cluster"])
    for name, n in sizes.most_common():
        rows = view[view["cluster"] == name].sort_values("popularity", ascending=False)
        top = rows["popularity"].max()
        with st.expander(f"{name} · {n} keywords · top popularity {top:.0f}"):
            st.write(", ".join(rows["keyword"].tolist()))

# --------------------------------------------------------------------------- actions
st.subheader("Use the keywords")
use = selected or []
st.caption(
    f"{len(use)} selected. Tick keywords in the table (✓); actions use the selected ones."
    if use
    else "Tick keywords in the table (✓) to use them below."
)
c1, c2, c3 = st.columns(3)
if c1.button("🔎 Create a search from selected", type="primary", disabled=not use):
    queries = use[:MAX_QUERIES_PER_SEARCH]
    langs_used = list(run.seeds) or [cfg.defaults.language]
    d = cfg.defaults
    search = create_search(
        engine(),
        primary_keyword=queries[0],
        custom_queries=queries,
        only_custom_queries=True,
        language=langs_used[0],
        languages=langs_used,
        ukrainian_only=d.ukrainian_sites_only,
        region=d.region,
        max_articles=d.max_articles,
        date_filter=d.date_filter,
        min_words=d.min_words,
        formats=list(d.formats),
        output_dir=d.output_dir,
        auto_save=False,
        provider=cfg.search.provider,
    )
    assert search.id is not None
    enqueue(engine(), search.id)
    st.session_state["current_search_id"] = search.id
    if len(use) > MAX_QUERIES_PER_SEARCH:
        st.warning(f"Only the first {MAX_QUERIES_PER_SEARCH} keywords were used.")
    st.switch_page("views/results.py")
with c2.popover("📋 Copy as SEO keys", disabled=not use):
    st.caption("Copy (icon at top right) and paste into SEO keys on the Write Article page.")
    st.code("\n".join(use), language=None)
csv = view.drop(columns=["sources"], errors="ignore").to_csv(index=False).encode("utf-8-sig")
c3.download_button(
    "⬇️ Download CSV (Excel)", csv, file_name=f"keywords-{run.id}.csv", mime="text/csv",
    on_click="ignore",
)  # fmt: skip
