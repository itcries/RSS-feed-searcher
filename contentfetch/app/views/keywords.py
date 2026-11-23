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
from contentfetch.core.difficulty import check as check_difficulty
from contentfetch.core.difficulty import opportunity
from contentfetch.core.jobs.queue import enqueue
from contentfetch.core.keywords import INTENT_LABELS, research
from contentfetch.core.pipeline import create_search
from contentfetch.core.plan import add_items as add_plan_items
from contentfetch.core.ranktrack import add_keywords as add_tracked
from contentfetch.core.sites import covering_page, site_pages
from contentfetch.db.models import KeywordResearch, PlanItem

MAX_QUERIES_PER_SEARCH = 30
MAX_DIFFICULTY_CHECKS = 30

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
for c, default in (("difficulty", float("nan")), ("kd_label", ""), ("opportunity", float("nan"))):
    if c not in df.columns:
        df[c] = default
# Our existing pages that already cover a keyword (needs the site indexed).
our_pages = site_pages(engine(), own=True)
df["on_our_site"] = (
    [(m.url if (m := covering_page(k, our_pages)) else "") for k in df["keyword"]]
    if our_pages
    else ""
)

checked = df["difficulty"].notna()
m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Keywords", len(df))
m2.metric("Questions", int(df["question"].sum()))
m3.metric("Commercial", int((df["intent"] == "commercial").sum()))
m4.metric("Topic clusters", df["cluster"].nunique())
m5.metric(
    "Difficulty checked", f"{int(checked.sum())}",
    help="Average difficulty of checked keywords: "
    + (f"{df.loc[checked, 'difficulty'].mean():.0f}" if checked.any() else "—"),
)  # fmt: skip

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

sort_by = st.radio(
    "Sort by", ["popularity", "opportunity", "difficulty"], horizontal=True, key=f"kws-{run.id}",
    format_func=lambda x: {"popularity": "Popularity", "opportunity": "Opportunity (popular & easy)",
                           "difficulty": "Difficulty (easiest first)"}[x],
)  # fmt: skip
view = view.sort_values(sort_by, ascending=sort_by == "difficulty", na_position="last")

tab_list, tab_clusters, tab_serp = st.tabs(
    [f"Keywords ({len(view)})", "By topic cluster", "Who ranks now"]
)
with tab_list:
    table = view[["keyword", "popularity", "difficulty", "kd_label", "opportunity", "intent",
                  "question", "cluster", "on_our_site", "words", "language", "hits",
                  "best_position"]].copy()  # fmt: skip
    table.insert(0, "select", False)
    edited = st.data_editor(
        table, key=f"kw-table-{run.id}", hide_index=True, width="stretch", height=480,
        disabled=[c for c in table.columns if c != "select"],
        column_config={
            "select": st.column_config.CheckboxColumn("✓", width="small"),
            "keyword": st.column_config.TextColumn("Keyword", width="large"),
            "popularity": st.column_config.ProgressColumn("Popularity", min_value=0, max_value=100,
                                                         format="%.0f"),
            "difficulty": st.column_config.ProgressColumn(
                "Difficulty", min_value=0, max_value=100, format="%.0f",
                help="0–100, estimated from who ranks in the top 10 now. Empty = not checked "
                "yet: tick keywords and press «Check difficulty».",
            ),
            "kd_label": st.column_config.TextColumn("Level"),
            "opportunity": st.column_config.ProgressColumn(
                "Opportunity", min_value=0, max_value=100, format="%.0f",
                help="Popularity × (100 − difficulty) / 100: popular keywords with weak "
                "competition score highest.",
            ),
            "intent": st.column_config.TextColumn("Intent"),
            "on_our_site": st.column_config.LinkColumn(
                "Already on our site", help="Our page whose title already covers this keyword "
                "(index your site on «Site & Competitors»). Writing another one would compete with it.",
            ),
            "question": st.column_config.CheckboxColumn("Question"),
            "cluster": st.column_config.TextColumn("Topic cluster", width="medium"),
            "hits": st.column_config.NumberColumn("Seen", help="How many expansions returned it"),
            "best_position": st.column_config.NumberColumn("Best pos.",
                                                           help="Best place in a suggestion list"),
        },
    )  # fmt: skip
    selected = [str(k) for k in edited.loc[edited["select"], "keyword"]]

with tab_serp:
    done_kw = [r for r in run.keywords if r.get("kd_top")]
    if not done_kw:
        st.write("Check difficulty for some keywords first.")
    else:
        pick_kw = st.selectbox("Keyword", [r["keyword"] for r in done_kw], key=f"kwserp-{run.id}")
        row = next(r for r in done_kw if r["keyword"] == pick_kw)
        st.caption(
            f"Difficulty {row['difficulty']:.0f} ({row['kd_label']}) · site strength "
            f"{row.get('kd_strength', 0):.2f} · titles targeting it {row.get('kd_targeting', 0):.0%}"
        )
        st.dataframe(pd.DataFrame(row["kd_top"]), hide_index=True, width="stretch")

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
    else "Tick keywords in the table (✓) to use them below. «Check difficulty» without a "
    "selection checks the 20 most popular unchecked keywords."
)
c0, c1, c2, c3 = st.columns(4)
unchecked_top = [
    r["keyword"] for _, r in view.sort_values("popularity", ascending=False).iterrows()
    if pd.isna(r["difficulty"])
][:20]  # fmt: skip
to_check = (use or unchecked_top)[:MAX_DIFFICULTY_CHECKS]
if c0.button(
    f"📊 Check difficulty ({len(to_check)})", disabled=not to_check,
    help="One search per keyword (about 2–3 seconds each). Uses the selected keywords, or the "
    f"20 most popular unchecked ones. At most {MAX_DIFFICULTY_CHECKS} at a time.",
):  # fmt: skip
    lang_of = {r["keyword"]: r["language"] for r in run.keywords}
    bar = st.progress(0.0, text="Checking who ranks now…")
    results = asyncio.run(
        check_difficulty(
            [(k, lang_of.get(k, "uk")) for k in to_check], cfg.search.searxng_url,
            progress=lambda d, t: bar.progress(d / t, text=f"Checking who ranks now… {d}/{t}"),
        )
    )  # fmt: skip
    bar.empty()
    by_kw = {d.keyword: d for d in results}
    failed = [d for d in results if d.error]
    rows = []
    for r in run.keywords:
        dif = by_kw.get(r["keyword"])
        if dif is not None and not dif.error:
            r = {**r, "difficulty": dif.score, "kd_label": dif.label,
                 "opportunity": opportunity(r["popularity"], dif.score), "kd_strength": dif.strength,
                 "kd_targeting": dif.targeting, "kd_top": dif.top}  # fmt: skip
        rows.append(r)
    with Session(engine()) as s2:
        db_run = s2.get(KeywordResearch, run.id)
        if db_run is not None:
            db_run.keywords = rows
            s2.add(db_run)
            s2.commit()
    if failed:
        st.warning(
            f"{len(failed)} keywords couldn't be checked ({failed[0].error}). Try again later."
        )
    st.session_state["kw-run"] = run.id
    st.rerun()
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
c4, c5 = st.columns(2)
if c4.button("📅 Add selected to the content plan", disabled=not use,
             help="Each selected keyword becomes one planned article."):  # fmt: skip
    lang_of = {r["keyword"]: r for r in run.keywords}
    items = [
        PlanItem(research_id=run.id, language=lang_of.get(k, {}).get("language", "uk"),
                 main_keyword=k, keywords=[k], popularity=float(lang_of.get(k, {}).get("popularity") or 0))
        for k in use
    ]  # fmt: skip
    add_plan_items(engine(), items)
    st.success(f"Added {len(items)} article(s) to the Content Plan.")
if c5.button("📈 Track positions of selected", disabled=not use):
    n = add_tracked(engine(), use, next(iter(run.seeds)) if run.seeds else "uk")
    st.success(f"Tracking {n} new keyword(s) on the Rank Tracking page.")
with c2.popover("📋 Copy as SEO keys", disabled=not use):
    st.caption("Copy (icon at top right) and paste into SEO keys on the Write Article page.")
    st.code("\n".join(use), language=None)
csv = (
    view.drop(columns=["sources", "kd_top", "select"], errors="ignore")
    .to_csv(index=False)
    .encode("utf-8-sig")
)
c3.download_button(
    "⬇️ Download CSV (Excel)", csv, file_name=f"keywords-{run.id}.csv", mime="text/csv",
    on_click="ignore",
)  # fmt: skip
