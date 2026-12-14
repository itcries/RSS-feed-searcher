"""Search Console: how published articles grow, pages losing traffic, queries on page 2."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.config import get_config, get_secrets
from contentfetch.core.gsc import LAG_DAYS, Gsc, GscError, performance_since
from contentfetch.db.models import Draft

st.title("📶 Search Console")
st.caption(
    "Real Google data for your site: clicks, impressions, average position and queries. "
    f"Google shows it with a delay of about {LAG_DAYS} days."
)
cfg = get_config()
key_file = get_secrets().gsc_credentials_file or ""
if not key_file or not cfg.site.gsc_property:
    st.info("Connect Search Console in **Settings → Website & competitors** (about 10 minutes, "
            "once).")  # fmt: skip
    st.stop()
try:
    gsc = Gsc(key_file, cfg.site.gsc_property)
except GscError as e:
    st.error(str(e))
    st.stop()

tab_pub, tab_drop, tab_q = st.tabs(
    ["🌱 Published articles", "📉 Pages losing traffic", "🎯 Queries on page 2"]
)

# --------------------------------------------------------------------------- published
with tab_pub:
    st.caption(
        "Articles you marked as published with their page address (Drafts page). Compare types "
        "of articles and approaches: which ones bring clicks."
    )
    with Session(engine()) as s:
        pub = [d for d in s.exec(select(Draft).order_by(col(Draft.id).desc())).all()
               if d.published_url and d.published_at]  # fmt: skip
    if not pub:
        st.write("No published articles with an address yet. On the Drafts page, set the status "
                 "to 🌐 Published and fill in the page address and date.")  # fmt: skip
    elif st.button(f"📥 Load data for {len(pub)} articles", type="primary"):
        rows = []
        bar = st.progress(0.0)
        try:
            for i, d in enumerate(pub, 1):
                assert d.published_at is not None
                t = performance_since(gsc, d.published_url, d.published_at)
                days = max(1, (date.today() - timedelta(days=LAG_DAYS) - d.published_at).days)
                rows.append({
                    "article": d.title or d.keyword, "type": d.template or "—",
                    "kind": "update" if d.update_of else "new",
                    "research": "yes" if d.searches else "no",
                    "published": d.published_at, "days": days, "clicks": t.clicks,
                    "clicks/day": round(t.clicks / days, 2), "impressions": t.impressions,
                    "position": t.position or None, "page": d.published_url,
                })  # fmt: skip
                bar.progress(i / len(pub))
        except GscError as e:
            st.error(str(e))
        bar.empty()
        if rows:
            df = pd.DataFrame(rows)
            st.dataframe(df, hide_index=True, width="stretch",
                         column_config={"page": st.column_config.LinkColumn("Page")})  # fmt: skip
            st.markdown("**What works** (average per article)")
            for by, label in (("type", "Article type"), ("kind", "New vs update"),
                              ("research", "Web research while writing")):  # fmt: skip
                g = df.groupby(by).agg(articles=("article", "count"),
                                       clicks_per_day=("clicks/day", "mean"),
                                       impressions=("impressions", "mean"),
                                       position=("position", "mean")).round(2).reset_index()  # fmt: skip
                st.caption(label)
                st.dataframe(g, hide_index=True, width="stretch")
            st.caption("Give articles 2–3 months: new pages in Google take time to settle.")

# --------------------------------------------------------------------------- drops
with tab_drop:
    st.caption(
        "Last 28 days vs the 28 days before. Pages that lost clicks or positions are the best "
        "candidates for an update: Write Article → 🔄 Update our existing article."
    )
    if st.button("📥 Compare periods"):
        try:
            st.session_state["gsc-drops"] = gsc.pages_change()
        except GscError as e:
            st.error(str(e))
    drops = st.session_state.get("gsc-drops")
    if drops is not None:
        df = pd.DataFrame(drops)
        if df.empty:
            st.write("No data yet.")
        else:
            df["change"] = df["clicks"] - df["clicks_before"]
            df = df[(df["change"] < 0) | ((df["position"] - df["position_before"]) > 1)]
            st.dataframe(
                df[["page", "clicks_before", "clicks", "change", "position_before", "position",
                    "impressions"]], hide_index=True, width="stretch",
                column_config={"page": st.column_config.LinkColumn("Page")},
            )  # fmt: skip

# --------------------------------------------------------------------------- page 2
with tab_q:
    st.caption(
        "Queries where the site already shows at positions 8–20: a little work (update the "
        "page, add the query as an SEO key, link to it) can bring them to the first page."
    )
    if st.button("📥 Load queries"):
        end = date.today() - timedelta(days=LAG_DAYS)
        try:
            rows = gsc.query(end - timedelta(days=28), end, ["query", "page"], row_limit=5000)
            st.session_state["gsc-q"] = [
                {"query": r["keys"][0], "page": r["keys"][1], "impressions": int(r["impressions"]),
                 "clicks": int(r["clicks"]), "position": round(r["position"], 1)}
                for r in rows if 8 <= r["position"] <= 20
            ]  # fmt: skip
        except GscError as e:
            st.error(str(e))
    q = st.session_state.get("gsc-q")
    if q is not None:
        df = pd.DataFrame(q)
        if df.empty:
            st.write("No queries at positions 8–20 in the last 28 days.")
        else:
            st.dataframe(df.sort_values("impressions", ascending=False), hide_index=True,
                         width="stretch",
                         column_config={"page": st.column_config.LinkColumn("Page")})  # fmt: skip
