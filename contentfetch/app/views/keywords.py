"""Keyword Research: real search queries from autocomplete, with popularity, intent, clusters,
difficulty and exports."""

from __future__ import annotations

import asyncio
import json

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import page_header, searxng_warning
from contentfetch.config import get_config
from contentfetch.core.difficulty import (
    background_status,
    should_restart,
    start_background,
)
from contentfetch.core.jobs.queue import enqueue
from contentfetch.core.keywords import (
    INTENT_LABELS,
    cluster_table,
    keywords_frame,
    mark_variants,
    research,
    to_excel,
)
from contentfetch.core.pipeline import create_search
from contentfetch.core.plan import add_items as add_plan_items
from contentfetch.core.ranktrack import add_keywords as add_tracked
from contentfetch.core.sites import covering_page, site_pages
from contentfetch.db.models import KeywordResearch, PlanItem

MAX_QUERIES_PER_SEARCH = 30
AUTO_DIFFICULTY_CHECKS = 100  # checked automatically; the rest by the button

page_header(
    "🔑 Keyword Research",
    "Real queries from search autocomplete: the seed, question forms, letters and commercial/"
    "local modifiers. Popularity is relative (how often and how high a query appears in "
    "suggestions); exact monthly volumes need a paid service.",
)
cfg = get_config()
searxng_warning()

# --------------------------------------------------------------------------- new research
with (
    st.expander("➕ New research", expanded=not st.session_state.get("kw-run")),
    st.form("kw-form"),
):
    c1, c2 = st.columns(2)
    seed_uk = c1.text_input("Seed phrase in Ukrainian", placeholder="оскарження влк")
    seed_ru = c2.text_input(
            "Same phrase in Russian (optional)", placeholder="обжалование ввк",
            help="No automatic translation: type how people search in Russian.",
        )  # fmt: skip
    c1, c2, c3 = st.columns(3)
    alphabet = c1.checkbox("Letters (seed + а, б, в…)", value=True,
                               help="Many more long-tail keywords.")  # fmt: skip
    modifiers = c2.checkbox(
            "Commercial & local modifiers", value=True,
            help="seed + адвокат, ціна, консультація, онлайн, зразок, через суд, Київ, Львів…",
        )  # fmt: skip
    deep = c3.checkbox("Second level (slower)", help="Also expands the 15 best results.")
    go = st.form_submit_button("🔑 Find keywords", type="primary")

if go:
    seeds = {k: v.strip() for k, v in (("uk", seed_uk), ("ru", seed_ru)) if v.strip()}
    if not seeds:
        st.error("Type a seed phrase.")
    else:
        bar = st.progress(0.0, text="Collecting suggestions…")
        keywords, errors = asyncio.run(
            research(
                seeds, cfg.search.searxng_url, alphabet=alphabet, modifiers=modifiers, deep=deep,
                progress=lambda d, t: bar.progress(min(1.0, d / max(t, 1)),
                                                   text=f"Collecting suggestions… {d}/{t}"),
            )
        )  # fmt: skip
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
            st.rerun()

# --------------------------------------------------------------------------- pick a research
with Session(engine()) as s:
    runs = list(s.exec(select(KeywordResearch).order_by(col(KeywordResearch.id).desc()).limit(100)))
if not runs:
    st.info(
        "Start with a seed phrase, e.g. «оскарження влк», «розлучення через суд», «ст. 130 купап»."
    )
    st.stop()
ids = [r.id for r in runs]
current = st.session_state.get("kw-run")
run = st.selectbox(
    "Research", runs, index=ids.index(current) if current in ids else 0,
    format_func=lambda r: f"#{r.id} · {' / '.join(r.seeds.values())} · {len(r.keywords)} keywords · "
    f"{r.created_at.astimezone():%Y-%m-%d %H:%M}",
)  # fmt: skip
assert run is not None
st.session_state["kw-run"] = run.id
rows = [dict(r) for r in run.keywords]
if not rows:
    st.write("No keywords in this research.")
    st.stop()
mark_variants(rows)
our_pages = site_pages(engine(), own=True)
for r in rows:
    m = covering_page(r["keyword"], our_pages) if our_pages else None
    r["on_our_site"] = m.url if m else ""
df = keywords_frame(rows)
df["kd_label"] = df["kd_label"].fillna("")

# --------------------------------------------------------------------------- filters
with st.container(border=True):
    f1, f2, f3, f4 = st.columns([3, 3, 3, 2])
    include = f1.text_input("Must contain (any of, comma-separated)", key=f"kwinc-{run.id}",
                            placeholder="адвокат, суд")  # fmt: skip
    exclude = f2.text_input("Exclude (negative words)", key=f"kwexc-{run.id}",
                            placeholder="безкоштовно, росія, реферат")  # fmt: skip
    intents = f3.multiselect("Intent", list(INTENT_LABELS), format_func=lambda i: INTENT_LABELS[i],
                             key=f"kwi-{run.id}")  # fmt: skip
    min_pop = f4.slider("Min popularity", 0, 100, 0, key=f"kwp-{run.id}")
    g1, g2, g3, g4 = st.columns([2, 2, 2, 3])
    only_q = g1.checkbox("Questions only", key=f"kwqq-{run.id}")
    hide_var = g2.checkbox("Hide word-order duplicates", value=True, key=f"kwv-{run.id}",
                           help="«влк оскарження» = «оскарження влк»: keep the more popular one.")  # fmt: skip
    hide_ours = g3.checkbox("Hide topics we already have", key=f"kwo-{run.id}",
                            disabled=not our_pages)  # fmt: skip
    sort_by = g4.selectbox(
        "Sort by", ["popularity", "opportunity", "difficulty"], key=f"kws-{run.id}",
        format_func=lambda x: {"popularity": "Popularity", "opportunity": "Opportunity (popular & easy)",
                               "difficulty": "Difficulty (easiest first)"}[x],
    )  # fmt: skip

langs = sorted(df["language"].dropna().unique())
mask = df["popularity"].fillna(0) >= min_pop
inc = [w.strip().lower() for w in include.split(",") if w.strip()]
exc = [w.strip().lower() for w in exclude.split(",") if w.strip()]
if inc:
    mask &= df["keyword"].map(lambda k: any(w in k for w in inc))
if exc:
    mask &= ~df["keyword"].map(lambda k: any(w in k for w in exc))
if intents:
    mask &= df["intent"].isin(intents)
if only_q:
    mask &= df["question"] == True  # noqa: E712
if hide_var:
    mask &= df["variant_of"].fillna("") == ""
if hide_ours:
    mask &= df["on_our_site"].fillna("") == ""
view = df[mask].sort_values(sort_by, ascending=sort_by == "difficulty", na_position="last")
view_rows = [r for r in rows if r["keyword"] in set(view["keyword"])]
clusters = cluster_table(view_rows)


# Difficulty fills in by itself: the most popular unchecked keywords are checked in the
# background as soon as the research is opened. A check stopped by a rate limit is started
# again a couple of minutes later, while the page is open.
def _auto_difficulty() -> None:
    bg = background_status(run.id)
    if bg is not None and not should_restart(run.id):
        return
    with Session(engine()) as s3:
        fresh = s3.get(KeywordResearch, run.id)
        current = [dict(r) for r in (fresh.keywords if fresh else [])]
    on_site = {r["keyword"]: r.get("on_our_site") or r.get("variant_of") for r in rows}
    todo = [
        (r["keyword"], r.get("language") or "uk")
        # Keywords the table shows by default (not word-order variants, not already on our
        # site) first, most popular first.
        for r in sorted(current, key=lambda r: (bool(on_site.get(r["keyword"])),
                                                -(r.get("popularity") or 0)))
        if r.get("difficulty") is None
    ][:AUTO_DIFFICULTY_CHECKS]  # fmt: skip
    start_background(engine(), run.id, todo, cfg.search.searxng_url)


_auto_difficulty()


# Streamlit fades everything on the page while it re-runs. Here it re-runs by itself during the
# background check, so the fade made the page blink and hard to read.
st.html(
    """<style>
    [data-testid="stElementContainer"][data-stale="true"],
    [data-testid="stTab"]:not([data-disabled]) { opacity: 1 !important; transition: none !important; }
    </style>"""
)


@st.fragment(run_every=3)
def _difficulty_progress() -> None:
    _auto_difficulty()
    bg = background_status(run.id)
    if not bg:
        return
    if bg["running"]:
        st.progress(bg["done"] / max(bg["total"], 1),
                    text=f"📊 Checking difficulty in the background… {bg['done']}/{bg['total']} "
                    + (f"— {bg['waiting']}" if bg.get("waiting") else
                       "(the table updates by itself)"))  # fmt: skip
        if bg["done"] and bg["done"] != st.session_state.get(f"kwbg-{run.id}"):
            st.session_state[f"kwbg-{run.id}"] = bg["done"]
            st.rerun(scope="app")
    elif st.session_state.get(f"kwbg-{run.id}") != "done":
        st.session_state[f"kwbg-{run.id}"] = "done"
        st.rerun(scope="app")
    elif bg["error"]:
        st.caption(f"⚠️ Some keywords couldn't be checked ({bg['error']}). "
                   + ("Nothing was found for them in search." if bg["error"] == "no results" else
                      "The check starts again by itself in about 2 minutes while this page is "
                      "open, or press **📊 Check difficulty**."))  # fmt: skip


_difficulty_progress()

checked = view["difficulty"].notna()
mc = st.columns(6)
mc[0].metric("Keywords", len(view), help=f"{len(df)} before filters")
mc[1].metric("Topic clusters", len(clusters))
mc[2].metric("Questions", int((view["question"] == True).sum()))  # noqa: E712
mc[3].metric("Commercial", int((view["intent"] == "commercial").sum()))
mc[4].metric("Difficulty checked", int(checked.sum()))
mc[5].metric("Already on our site", int((view["on_our_site"].fillna("") != "").sum()))

tab_kw, tab_cl, tab_q, tab_serp = st.tabs(
    [f"🔤 Keywords ({len(view)})", f"🧩 Clusters ({len(clusters)})",
     f"❓ Questions ({int((view['question'] == True).sum())})", "🏆 Who ranks now"]  # noqa: E712
)  # fmt: skip

KW_CONFIG = {
    "select": st.column_config.CheckboxColumn("✓", width="small"),
    "keyword": st.column_config.TextColumn("Keyword", width="large"),
    "popularity": st.column_config.ProgressColumn("Popularity", min_value=0, max_value=100, format="%.0f"),
    "difficulty": st.column_config.ProgressColumn(
        "Difficulty", min_value=0, max_value=100, format="%.0f",
        help="0–100 from who ranks in the top 10 now. Empty = not checked yet.",
    ),
    "kd_label": st.column_config.TextColumn("Level"),
    "opportunity": st.column_config.ProgressColumn(
        "Opportunity", min_value=0, max_value=100, format="%.0f",
        help="Popularity × (100 − difficulty) / 100.",
    ),
    "on_our_site": st.column_config.LinkColumn("Already on our site"),
    "question": st.column_config.CheckboxColumn("Q"),
    "cluster": st.column_config.TextColumn("Topic cluster", width="medium"),
    "hits": st.column_config.NumberColumn("Seen", help="How many expansions returned it"),
    "best_position": st.column_config.NumberColumn("Best pos."),
    "variant_of": None, "sources": None, "words": None,
}  # fmt: skip

with tab_kw:
    table = view.copy()
    table.insert(0, "select", False)
    edited = st.data_editor(
        table, key=f"kw-table-{run.id}", hide_index=True, width="stretch", height=460,
        disabled=[c for c in table.columns if c != "select"], column_config=KW_CONFIG,
    )  # fmt: skip
    selected = [str(k) for k in edited.loc[edited["select"], "keyword"]]

with tab_cl:
    st.caption(
        "One row per topic: write one page per cluster (main keyword in the H1, the rest as SEO "
        "keys and H2s). **Priority** = popularity × ease × business value of the intent."
    )
    cl_df = pd.DataFrame(clusters)
    if not cl_df.empty:
        cl_df.insert(0, "add", False)
        cl_edit = st.data_editor(
            cl_df, key=f"cl-table-{run.id}", hide_index=True, width="stretch", height=420,
            disabled=[c for c in cl_df.columns if c != "add"],
            column_config={
                "add": st.column_config.CheckboxColumn("✓", width="small"),
                "cluster": None,
                "main_keyword": st.column_config.TextColumn("Main keyword", width="large"),
                "priority": st.column_config.ProgressColumn("Priority", min_value=0,
                                                            max_value=max(1.0, cl_df["priority"].max()),
                                                            format="%.0f"),
                "top_popularity": st.column_config.NumberColumn("Top pop.", format="%.0f"),
                "total_popularity": None,
                "avg_difficulty": st.column_config.NumberColumn("Avg KD", format="%.0f"),
                "suggested_page": st.column_config.TextColumn("Suggested page"),
                "all_keywords": st.column_config.TextColumn("Keywords", width="large"),
            },
        )  # fmt: skip
        chosen = cl_edit[cl_edit["add"]]
        if st.button(f"📅 Add {len(chosen)} cluster(s) to the content plan", disabled=chosen.empty,
                     type="primary"):  # fmt: skip
            by_cluster: dict[str, list[dict]] = {}
            for r in view_rows:
                by_cluster.setdefault(r.get("cluster") or r["keyword"], []).append(r)
            items = []
            for _, c in chosen.iterrows():
                rs = sorted(
                    by_cluster.get(c["cluster"], []), key=lambda r: -float(r.get("popularity") or 0)
                )
                items.append(PlanItem(
                    research_id=run.id, language=rs[0].get("language", "uk") if rs else "uk",
                    main_keyword=c["main_keyword"], keywords=[r["keyword"] for r in rs[:10]],
                    popularity=float(c["top_popularity"] or 0),
                    difficulty=None if pd.isna(c["avg_difficulty"]) else float(c["avg_difficulty"]),
                    notes=f"Suggested page: {c['suggested_page']}",
                ))  # fmt: skip
            add_plan_items(engine(), items)
            st.success(f"Added {len(items)} article(s) to the Content Plan.")

with tab_q:
    q = view[view["question"] == True]  # noqa: E712
    st.caption("Questions people ask: use them as H2s and in the FAQ block.")
    st.dataframe(q[["keyword", "popularity", "intent", "cluster"]], hide_index=True,
                 width="stretch", column_config=KW_CONFIG)  # fmt: skip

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

# --------------------------------------------------------------------------- actions
use = selected or []
with st.container(border=True):
    st.markdown(f"**Use the keywords** · {len(use)} selected" if use else
                "**Use the keywords** · tick keywords (✓) in the Keywords tab")  # fmt: skip
    a = st.columns(5)
    lang_of = {r["keyword"]: r["language"] for r in run.keywords}
    unchecked = [
        r["keyword"]
        for _, r in pd.concat([view, df[~df["keyword"].isin(view["keyword"])]]).iterrows()
        if pd.isna(r["difficulty"])
    ]  # what the filters show first, in the table's order; then the rest  # fmt: skip
    to_check = [k for k in use if k in unchecked] if use else unchecked
    running = (background_status(run.id) or {}).get("running", False)
    if a[0].button(f"📊 Check difficulty ({len(to_check)})", disabled=not to_check or running,
                   help="Runs in the background, about 1.5 s per keyword: the selected ones, or "
                   "all unchecked (most popular first). The table fills in as it goes."):  # fmt: skip
        start_background(engine(), run.id, [(k, lang_of.get(k, "uk")) for k in to_check],
                         cfg.search.searxng_url)  # fmt: skip
        st.rerun()
    if a[1].button("🔎 Search sources", disabled=not use, type="primary",
                   help="Creates a search with the selected keywords as queries."):  # fmt: skip
        queries = use[:MAX_QUERIES_PER_SEARCH]
        langs_used = list(run.seeds) or [cfg.defaults.language]
        d = cfg.defaults
        search = create_search(
            engine(), primary_keyword=queries[0], custom_queries=queries, only_custom_queries=True,
            language=langs_used[0], languages=langs_used, ukrainian_only=d.ukrainian_sites_only,
            region=d.region, max_articles=d.max_articles, date_filter=d.date_filter,
            min_words=d.min_words, formats=list(d.formats), output_dir=d.output_dir,
            auto_save=False, provider=cfg.search.provider,
        )  # fmt: skip
        assert search.id is not None
        enqueue(engine(), search.id)
        st.session_state["current_search_id"] = search.id
        st.switch_page("views/results.py")
    if a[2].button("📅 Add to plan", disabled=not use, help="One planned article per keyword."):
        lang_of = {r["keyword"]: r for r in run.keywords}
        add_plan_items(engine(), [
            PlanItem(research_id=run.id, language=lang_of.get(k, {}).get("language", "uk"),
                     main_keyword=k, keywords=[k],
                     popularity=float(lang_of.get(k, {}).get("popularity") or 0))
            for k in use
        ])  # fmt: skip
        st.success(f"Added {len(use)} article(s) to the Content Plan.")
    if a[3].button("📈 Track positions", disabled=not use):
        n = add_tracked(engine(), use, next(iter(run.seeds)) if run.seeds else "uk")
        st.success(f"Tracking {n} new keyword(s) on the Rank Tracking page.")
    with a[4].popover("📋 Copy as SEO keys", disabled=not use):
        st.code("\n".join(use), language=None)

# --------------------------------------------------------------------------- downloads
with st.container(border=True):
    st.markdown("**⬇️ Download** (what the filters show now)")
    seed_slug = "-".join(run.seeds.values()).replace(" ", "-")[:50] or f"research-{run.id}"
    dl = st.columns(4)
    dl[0].download_button(
        "Keywords · CSV", view.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"keywords-{seed_slug}.csv", mime="text/csv", on_click="ignore",
    )  # fmt: skip
    dl[1].download_button(
        "Clusters · CSV", pd.DataFrame(clusters).to_csv(index=False).encode("utf-8-sig"),
        file_name=f"clusters-{seed_slug}.csv", mime="text/csv", on_click="ignore",
    )  # fmt: skip
    dl[2].download_button(
        "Excel · keywords + clusters + questions", to_excel(view_rows),
        file_name=f"keywords-{seed_slug}.xlsx", on_click="ignore", type="primary",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )  # fmt: skip
    dl[3].download_button(
        "JSON", json.dumps({"seeds": run.seeds, "keywords": view.to_dict("records"),
                            "clusters": clusters}, ensure_ascii=False, indent=1, default=str),
        file_name=f"keywords-{seed_slug}.json", mime="application/json", on_click="ignore",
    )  # fmt: skip
    st.caption(
        f"{len(langs)} language(s): {', '.join(langs)}. CSV opens in Excel and Google Sheets."
    )
