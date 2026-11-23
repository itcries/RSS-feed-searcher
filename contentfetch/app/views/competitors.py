"""Site & Competitors: index our site and competitors' sites; find topics only they cover."""

from __future__ import annotations

import asyncio

import pandas as pd
import streamlit as st
from sqlmodel import Session, select

from contentfetch.app.state import engine
from contentfetch.config import get_config
from contentfetch.core import plan
from contentfetch.core.sites import competitor_gaps, index_site, site_pages, topic_of
from contentfetch.core.urls import domain_of
from contentfetch.db.models import Draft, PlanItem, SitePage

st.title("🥊 Site & Competitors")
cfg = get_config()
eng = engine()
st.caption(
    "Reads sitemaps (robots.txt respected, a pause between requests). Your site's pages are "
    "used to avoid duplicate topics and for internal links; competitors' pages show topics "
    "they cover and you don't."
)


def _index(site: str, own: bool) -> None:
    bar = st.progress(0.0, text=f"Reading {site}…")
    n = asyncio.run(
        index_site(eng, cfg, site, own,
                   progress=lambda d, t: bar.progress(d / max(t, 1), text=f"Reading {site}… {d}/{t}"))
    )  # fmt: skip
    bar.empty()
    if n:
        st.success(f"{site}: {n} pages indexed.")
    else:
        st.error(f"No pages found for {site}: no sitemap, or robots.txt blocks it.")


tab_gap, tab_comp, tab_mine = st.tabs(["Topic gaps", "Competitors' pages", "My site"])

# --------------------------------------------------------------------------- my site
with tab_mine:
    if not cfg.site.url:
        st.warning("Set your site address in **Settings → Website & competitors**.")
    else:
        mine = site_pages(eng, own=True)
        st.write(f"**{cfg.site.url}** · {len(mine)} pages indexed")
        if st.button("🔄 Index my site", type="primary"):
            _index(cfg.site.url, own=True)
            st.rerun()
        if mine:
            st.dataframe(pd.DataFrame([{"title": p.title, "h1": p.h1, "url": p.url, "updated": p.lastmod}
                                       for p in mine]), hide_index=True, width="stretch")  # fmt: skip

# --------------------------------------------------------------------------- competitors
with tab_comp:
    comps = cfg.site.competitors
    if not comps:
        st.info("Add competitor domains in **Settings → Website & competitors** (one per line).")
    for c in comps:
        pages = site_pages(eng, own=False, site=c)
        c1, c2 = st.columns([3, 1])
        c1.write(f"**{c}** · {len(pages)} pages indexed")
        if c2.button("🔄 Index", key=f"idx-{c}"):
            _index(c, own=False)
            st.rerun()
    if comps and st.button("🔄 Index all competitors"):
        for c in comps:
            _index(c, own=False)
        st.rerun()
    allp = site_pages(eng, own=False)
    if allp:
        st.dataframe(pd.DataFrame([{"site": p.site, "title": p.title or p.h1, "url": p.url,
                                    "updated": p.lastmod} for p in allp]),
                     hide_index=True, width="stretch", height=400)  # fmt: skip

# --------------------------------------------------------------------------- gaps
with tab_gap:
    comp_pages = [p for p in site_pages(eng, own=False) if domain_of(p.url) in
                  {domain_of("https://" + c) for c in cfg.site.competitors}]  # fmt: skip
    if not comp_pages:
        st.info("Index at least one competitor first (tab «Competitors' pages»).")
        st.stop()
    with Session(eng) as s:
        ours = [p.title or p.h1 for p in s.exec(select(SitePage).where(SitePage.own == True)).all()]  # noqa: E712
        ours += [d.title for d in s.exec(select(Draft)).all()]
        ours += [i.main_keyword for i in s.exec(select(PlanItem)).all()]
    c1, c2 = st.columns([3, 1])
    strict = c2.slider("Similarity limit", 0.2, 0.8, 0.5, 0.05,
                       help="A competitor topic counts as covered when one of our titles has at "
                       "least this share of its words. Lower = fewer, more distinct gaps.")  # fmt: skip
    gaps = competitor_gaps(comp_pages, ours, strict)
    c1.write(
        f"**{len(gaps)} topics** on {len({g.site for g, _ in gaps})} competitor site(s) that none "
        f"of our {len(ours)} pages, drafts or plan items covers."
        + (
            ""
            if cfg.site.url and any(True for _ in ours)
            else " (Index your site for a fair comparison.)"
        )
    )
    q = st.text_input("Filter", placeholder="влк, відстрочка…")
    rows = [
        {"add": False, "topic": topic_of(p), "site": p.site, "closest of ours": f"{sim:.0%}",
         "url": p.url, "updated": p.lastmod}
        for p, sim in gaps
        if not q or q.lower() in (p.title + p.h1).lower()
    ]  # fmt: skip
    if rows:
        df = pd.DataFrame(rows)
        edited = st.data_editor(
            df, hide_index=True, width="stretch", height=480, key="gaps",
            disabled=[c for c in df.columns if c not in ("add", "topic")],
            column_config={"add": st.column_config.CheckboxColumn("✓", width="small"),
                           "topic": st.column_config.TextColumn("Topic (editable)", width="large"),
                           "url": st.column_config.LinkColumn("Competitor page")},
        )  # fmt: skip
        chosen = edited[edited["add"]]
        if st.button(f"📅 Add {len(chosen)} topic(s) to the content plan", type="primary",
                     disabled=chosen.empty):  # fmt: skip
            items = [
                PlanItem(main_keyword=str(r["topic"]).lower(), keywords=[str(r["topic"]).lower()],
                         notes=f"Gap vs {r['site']}: {r['url']}")
                for _, r in chosen.iterrows()
            ]  # fmt: skip
            plan.add_items(eng, items)
            st.success(f"Added {len(items)} topic(s). Tip: run Keyword Research on them for keys.")
