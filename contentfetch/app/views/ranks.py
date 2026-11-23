"""Rank Tracking: weekly positions of our site for tracked keywords."""

from __future__ import annotations

import asyncio

import pandas as pd
import streamlit as st
from sqlmodel import Session, select

from contentfetch.app.state import engine
from contentfetch.config import get_config
from contentfetch.core import ranktrack
from contentfetch.db.models import TrackedKeyword

st.title("📈 Rank Tracking")
cfg = get_config()
eng = engine()
st.caption(
    f"Where **{cfg.site.url or 'your site'}** appears for your keywords (top "
    f"{cfg.site.rank_pages * 10}), checked through SearXNG"
    + (" once a week automatically." if cfg.site.track_weekly else ".")
    + " Positions are close to Google's, not identical: use them to follow the trend."
)
if not cfg.site.url:
    st.warning("Set your site address in **Settings → Website & competitors** first.")

with st.form("add-kw"):
    new = st.text_area("Add keywords to track (one per line)", height=90,
                       placeholder="оскарження влк\nвідстрочка по догляду за батьками")  # fmt: skip
    lang = st.radio("Language", ["uk", "ru"], horizontal=True)
    if st.form_submit_button("Add"):
        n = ranktrack.add_keywords(eng, new.splitlines(), lang)
        st.toast(f"Added {n} keyword(s)")
st.caption("You can also add keywords from **Keyword Research** (tick them → Track positions).")

with Session(eng) as s:
    tracked = list(s.exec(select(TrackedKeyword)).all())
if not tracked:
    st.stop()

hist = pd.DataFrame(ranktrack.history(eng))
latest: dict[int, dict] = {}
previous: dict[int, dict] = {}
if not hist.empty:
    for kid, g in hist.groupby("keyword_id"):
        g = g.sort_values("checked_at")
        latest[int(kid)] = g.iloc[-1].to_dict()
        if len(g) > 1:
            previous[int(kid)] = g.iloc[-2].to_dict()


def _pos(row: dict | None) -> float | None:
    if not row or row.get("position") is None or pd.isna(row.get("position")):
        return None
    return float(row["position"])


rows = []
for k in tracked:
    assert k.id is not None
    now, before = _pos(latest.get(k.id)), _pos(previous.get(k.id))
    change = None if now is None or before is None else before - now
    rows.append(
        {
            "id": k.id,
            "active": k.active,
            "keyword": k.keyword,
            "position": now,
            "change": change,
            "our page": (latest.get(k.id) or {}).get("url", ""),
            "last check": (latest.get(k.id) or {}).get("checked_at"),
            "note": (latest.get(k.id) or {}).get("error", ""),
        }
    )
table = pd.DataFrame(rows)
in_top10 = int((table["position"].fillna(999) <= 10).sum())
m1, m2, m3 = st.columns(3)
m1.metric("Tracked keywords", len(table))
m2.metric("In top 10", in_top10)
m3.metric("Not found", int(table["position"].isna().sum()))
edited = st.data_editor(
    table, hide_index=True, width="stretch", key="ranks-table",
    disabled=[c for c in table.columns if c != "active"],
    column_config={
        "id": None,
        "active": st.column_config.CheckboxColumn("Track"),
        "keyword": st.column_config.TextColumn("Keyword", width="large"),
        "position": st.column_config.NumberColumn("Position", help="Empty = not in the checked results"),
        "change": st.column_config.NumberColumn("Change", help="+ = moved up since the previous check"),
        "our page": st.column_config.LinkColumn("Our page"),
    },
)  # fmt: skip
with Session(eng) as s:
    dirty = False
    for _, r in edited.iterrows():
        tk = s.get(TrackedKeyword, int(r["id"]))
        if tk is not None and tk.active != bool(r["active"]):
            tk.active = bool(r["active"])
            s.add(tk)
            dirty = True
    if dirty:
        s.commit()

if st.button("🔄 Check positions now", type="primary", disabled=not cfg.site.url):
    bar = st.progress(0.0, text="Checking…")
    n = asyncio.run(
        ranktrack.check_all(
            eng, cfg, progress=lambda d, t: bar.progress(d / t, text=f"Checking… {d}/{t}")
        )
    )
    st.success(f"Checked {n} keyword(s).")
    st.rerun()

if not hist.empty and hist["position"].notna().any():
    st.subheader("History")
    pick = st.multiselect("Keywords", sorted(hist["keyword"].unique()),
                          default=sorted(hist["keyword"].unique())[:5])  # fmt: skip
    chart = hist[hist["keyword"].isin(pick)].pivot_table(
        index="checked_at", columns="keyword", values="position", aggfunc="min"
    )
    st.line_chart(-chart, y_label="− position (higher = better)")
