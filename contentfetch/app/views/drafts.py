"""Drafts: every article written with Claude, from all searches."""

from __future__ import annotations

import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.drafts_ui import DRAFT_STATUS, VERDICT, render_draft
from contentfetch.app.state import engine
from contentfetch.db.models import Draft, Search

st.title("📝 Drafts")
st.caption(
    "All articles written with Claude, newest first. Open one to read, edit, rewrite with "
    "your comments or download it."
)

with Session(engine()) as s:
    drafts = list(s.exec(select(Draft).order_by(col(Draft.id).desc())).all())
    searches = {x.id: x for x in s.exec(select(Search)).all()}

if not drafts:
    st.info("No drafts yet. Write one on the **Write Article** page.")
    st.stop()

c1, c2, c3, c4, c5 = st.columns([3, 3, 1, 2, 2])
query = c1.text_input("Find in title or keyword", key="drafts-q")
by_search = c2.multiselect(
    "Search", sorted({d.search_id for d in drafts}, reverse=True),
    format_func=lambda i: f"#{i} · {searches[i].primary_keyword}" if i in searches else f"#{i}",
    key="drafts-search",
)  # fmt: skip
langs = c3.multiselect("Language", sorted({d.language for d in drafts}), key="drafts-lang")
statuses = c5.multiselect(
    "Status", list(DRAFT_STATUS), format_func=lambda v: DRAFT_STATUS[v], key="drafts-status"
)
verdicts = c4.multiselect(
    "Originality", list(VERDICT), format_func=lambda v: VERDICT[v].split(":")[0],
    key="drafts-verdict",
)  # fmt: skip

shown = [
    d
    for d in drafts
    if (not query or query.lower() in f"{d.title} {d.keyword} {d.meta_title}".lower())
    and (not by_search or d.search_id in by_search)
    and (not langs or d.language in langs)
    and (not verdicts or (d.originality or {}).get("verdict") in verdicts)
    and (not statuses or d.status in statuses)
]
needs_update = [d for d in drafts if d.fresh_status == "update"]
if needs_update:
    st.warning(
        f"⚖️ {len(needs_update)} draft(s) may be out of date legally: "
        + ", ".join(f"#{d.id}" for d in needs_update)
        + ". Open them and see «Legal freshness»."
    )
total = sum(d.cost_usd for d in shown)
st.caption(f"{len(shown)} of {len(drafts)} drafts · total cost ${total:.2f}")
for d in shown:
    search = searches.get(d.search_id)
    if search is not None:
        render_draft(d, search, show_search=True)
