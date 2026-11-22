"""Library: every past search and saved article, with full-text search."""

from __future__ import annotations

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import STATUS_LABEL, open_in_finder
from contentfetch.core.library import LibraryFilters, article_files, facet_values, search_library
from contentfetch.db.models import Article, Search

st.title("📚 Library")

tab_articles, tab_searches = st.tabs(["Saved articles", "Searches"])

with tab_articles:
    facets = facet_values(engine())
    query = st.text_input(
        "Search inside saved articles",
        placeholder='Words must all appear; use "quotes" for an exact phrase',
    )
    c1, c2, c3, c4 = st.columns(4)
    keywords = c1.multiselect("Search keyword", facets["keywords"])
    domains = c2.multiselect("Site", facets["domains"])
    languages = c3.multiselect("Language", facets["languages"])
    date_range = c4.date_input("Published between", value=[], format="YYYY-MM-DD")
    include_unsaved = st.checkbox("Also include extracted but unsaved articles", value=False)

    p_from = date_range[0] if isinstance(date_range, tuple) and len(date_range) >= 1 else None
    p_to = date_range[1] if isinstance(date_range, tuple) and len(date_range) == 2 else None
    rows = search_library(
        engine(),
        LibraryFilters(
            query=query,
            keywords=keywords or None,
            domains=domains or None,
            languages=languages or None,
            published_from=p_from,
            published_to=p_to,
            saved_only=not include_unsaved,
        ),
    )
    st.caption(f"{len(rows)} article(s)" + (" (showing the first 200)" if len(rows) == 200 else ""))
    if not rows:
        st.info("Nothing here yet." if not query else "No matches.")
    for r in rows:
        with st.container(border=True):
            top = st.columns([6, 1])
            top[0].markdown(f"**{r['title']}**")
            top[1].markdown(f"`{round(r['score'] or 0)}`")
            meta = " · ".join(
                str(x)
                for x in (
                    r["site_name"] or r["domain"],
                    r["author"],
                    r["published"],
                    r["language"],
                    f"{r['word_count']} words",
                    f"search: {r['primary_keyword']}",
                    None if r["saved"] else "not saved",
                )
                if x
            )
            st.caption(meta)
            if r["snippet"]:
                st.markdown(f"> {r['snippet'].strip()}")
            b = st.columns(4)
            files = article_files(engine(), r["id"])
            main_file = files.get("md") or next(iter(files.values()), None)
            if main_file and b[0].button("📄 Open", key=f"open-{r['id']}"):
                open_in_finder(main_file)
            if main_file and b[1].button("📂 Finder", key=f"reveal-{r['id']}"):
                open_in_finder(main_file, reveal=True)
            b[2].link_button("↗ Original", r["url"])
            with b[3].popover("📖 Read"):
                with Session(engine()) as s:
                    art = s.get(Article, r["id"])
                if art is not None:
                    st.markdown(f"### {art.title}")
                    st.markdown(art.markdown)

with tab_searches:
    with Session(engine()) as s:
        searches = s.exec(select(Search).order_by(col(Search.id).desc())).all()
    if not searches:
        st.info("No searches yet.")
    else:
        df = pd.DataFrame(
            [
                {
                    "id": x.id,
                    "date": x.created_at.strftime("%Y-%m-%d %H:%M"),
                    "keyword": x.primary_keyword,
                    "secondary": ", ".join(x.secondary_keywords or []),
                    "lang": x.language,
                    "status": STATUS_LABEL.get(x.status, x.status),
                    "found": x.n_found,
                    "extracted": x.n_extracted,
                    "skipped": x.n_skipped,
                    "saved": x.n_saved,
                    "folder": x.folder_path or "",
                }
                for x in searches
            ]
        )
        st.dataframe(df, hide_index=True, use_container_width=True)
        with_folder = [x for x in searches if x.folder_path]
        if with_folder:
            pick = st.selectbox(
                "Open a search folder",
                with_folder,
                format_func=lambda x: f"#{x.id} · {x.primary_keyword} · {x.folder_path}",
            )
            c1, c2 = st.columns([1, 1])
            if c1.button("📂 Open in Finder") and pick is not None and pick.folder_path:
                open_in_finder(pick.folder_path)
            if c2.button("Open in Results") and pick is not None:
                st.session_state["current_search_id"] = pick.id
                st.switch_page("pages/results.py")
