"""Content Plan: one article per keyword cluster, written in the background with a cost limit."""

from __future__ import annotations

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.config import get_config, get_secrets
from contentfetch.core import plan
from contentfetch.db.models import Draft, KeywordResearch, PlanItem

st.title("📅 Content Plan")
st.caption(
    "Turn keyword research into a list of articles (one per topic cluster), ordered by "
    "opportunity. «Write next» finds sources and writes drafts in the background, one after "
    "another, within your cost limit."
)
cfg = get_config()
eng = engine()
if not get_secrets().get("anthropic"):
    st.warning("Writing needs your Claude API key (Settings → Writing).")

# --------------------------------------------------------------------------- add from research
with Session(eng) as s:
    runs = list(s.exec(select(KeywordResearch).order_by(col(KeywordResearch.id).desc()).limit(50)))
with st.expander("➕ Add articles from a keyword research", expanded=not plan.list_items(eng)):
    if not runs:
        st.info("Run a **Keyword Research** first.")
    else:
        run = st.selectbox(
            "Keyword research", runs,
            format_func=lambda r: f"#{r.id} · {' / '.join(r.seeds.values())} · {len(r.keywords)} keywords",
        )  # fmt: skip
        c1, c2, c3 = st.columns(3)
        max_items = c1.number_input("Articles to add", 1, 100, 10)
        min_pop = c2.slider("Min popularity", 0, 100, 10)
        skip_existing = c3.checkbox(
            "Skip topics we already have a page for", value=True,
            help="Needs your site indexed (Site & Competitors → My site).",
        )  # fmt: skip
        assert run is not None
        preview = plan.items_from_research(eng, run, int(max_items), min_pop, skip_existing)
        if preview:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "main keyword": i.main_keyword,
                            "popularity": i.popularity,
                            "difficulty": i.difficulty,
                            "opportunity": i.opportunity,
                            "related keywords": ", ".join(i.keywords[1:6]),
                            "we already have": i.existing_url,
                        }
                        for i in preview
                    ]
                ),
                hide_index=True,
                width="stretch",
            )
            st.caption(
                "Tip: check difficulty in Keyword Research first; then the order uses opportunity."
            )
            if st.button(f"Add {len(preview)} articles to the plan", type="primary"):
                plan.add_items(eng, preview)
                st.rerun()
        else:
            st.write("Nothing new to add with these filters.")

# --------------------------------------------------------------------------- the plan
items = plan.list_items(eng)
if not items:
    st.stop()
with Session(eng) as s:
    drafts = {d.id: d for d in s.exec(select(Draft)).all()}

counts = pd.Series([i.status for i in items]).value_counts()
cols = st.columns(5)
for c, key in zip(cols, ["planned", "queued", "written", "reviewed", "published"], strict=True):
    c.metric(plan.STATUSES[key], int(counts.get(key, 0)))
spent = sum(d.cost_usd for d in drafts.values() if d.plan_item_id)
st.caption(f"Spent on plan articles so far: ${spent:.2f}")

df = pd.DataFrame(
    [
        {
            "select": False,
            "id": i.id,
            "priority": i.priority,
            "status": i.status,
            "main keyword": i.main_keyword,
            "opportunity": i.opportunity,
            "popularity": i.popularity,
            "difficulty": i.difficulty,
            "we already have": i.existing_url,
            "draft": (drafts[i.draft_id].title if i.draft_id in drafts else ""),
            "note / error": i.error or i.notes,
        }
        for i in items
    ]
)
edited = st.data_editor(
    df, key="plan-table", hide_index=True, width="stretch", height=460,
    disabled=["id", "main keyword", "opportunity", "popularity", "difficulty",
              "we already have", "draft", "note / error"],
    column_config={
        "select": st.column_config.CheckboxColumn("✓", width="small"),
        "id": None,
        "priority": st.column_config.NumberColumn("Order", help="Lower = written sooner"),
        "status": st.column_config.SelectboxColumn("Status", options=list(plan.STATUSES),
                                                   required=True),
        "opportunity": st.column_config.ProgressColumn("Opportunity", min_value=0, max_value=100,
                                                       format="%.0f"),
        "popularity": st.column_config.ProgressColumn("Popularity", min_value=0, max_value=100,
                                                      format="%.0f"),
        "difficulty": st.column_config.NumberColumn("KD", format="%.0f"),
        "main keyword": st.column_config.TextColumn("Main keyword", width="large"),
    },
)  # fmt: skip

# Save order / status edits.
changes = 0
with Session(eng) as s:
    for _, row in edited.iterrows():
        item = s.get(PlanItem, int(row["id"]))
        if item is None:
            continue
        if item.priority != int(row["priority"]) or item.status != row["status"]:
            item.priority, item.status = int(row["priority"]), str(row["status"])
            s.add(item)
            changes += 1
    if changes:
        s.commit()
if changes:
    st.toast(f"Saved {changes} change(s)")

selected = [int(r["id"]) for _, r in edited.iterrows() if r["select"]]
st.subheader("Write")
c1, c2, c3 = st.columns([2, 2, 3])
n_next = c1.number_input("How many", 1, 20, 3)
limit = c2.number_input("Cost limit for this run ($)", 0.1, 100.0, float(cfg.site.batch_cost_limit),
                        step=0.5)  # fmt: skip
todo = (
    selected or [i.id for i in items if i.status == "planned" and i.id is not None][: int(n_next)]
)
c3.write("")
if c3.button(
    f"✍️ Write {'selected' if selected else 'next'} ({len(todo)})", type="primary",
    disabled=not todo or not get_secrets().get("anthropic"),
    help="Each article: search for sources (~1–2 min), then Claude writes (~1–3 min). Runs in "
    "the background; you can leave this page.",
):  # fmt: skip
    n = plan.write_next(eng, cfg, todo, float(limit))
    st.success(
        f"Queued {n} article(s). Statuses update here; finished drafts appear on the Drafts page."
    )
    st.rerun()
c1, c2 = st.columns(2)
if c1.button("🗑 Remove selected from plan", disabled=not selected):
    with Session(eng) as s:
        for i in selected:
            row = s.get(PlanItem, i)
            if row is not None:
                s.delete(row)
        s.commit()
    st.rerun()
if c2.button("🔄 Refresh"):
    st.rerun()
st.caption(
    "Drafts written from the plan are on the **Drafts** page (SEO check, rewrite, Russian "
    "version, downloads). Set a draft's status to *reviewed* or *published* there."
)
