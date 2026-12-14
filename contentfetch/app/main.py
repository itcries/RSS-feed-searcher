"""Streamlit entry point: ``streamlit run contentfetch/app/main.py``."""

from __future__ import annotations

import sys
from pathlib import Path

# Streamlit runs this file as a script; make the package importable.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from contentfetch.app.state import bootstrap  # noqa: E402
from contentfetch.app.ui import sidebar_status  # noqa: E402

st.set_page_config(page_title="ContentFetch", page_icon="📰", layout="wide")
bootstrap()

# Not "pages": Streamlit would also list that folder in the sidebar by file name.
PAGES = Path(__file__).parent / "views"
nav = st.navigation(
    {
        "": [st.Page(PAGES / "home.py", title="Home", icon="🏠", default=True)],
        "1 · Research": [
            st.Page(PAGES / "keywords.py", title="Keyword Research", icon="🔑"),
            st.Page(PAGES / "new_search.py", title="Find Sources", icon="🔎"),
            st.Page(PAGES / "results.py", title="Results", icon="📊"),
            st.Page(PAGES / "library.py", title="Library", icon="📚"),
        ],
        "2 · Write": [
            st.Page(PAGES / "plan.py", title="Content Plan", icon="📅"),
            st.Page(PAGES / "write.py", title="Write Article", icon="✍️"),
            st.Page(PAGES / "drafts.py", title="Drafts", icon="📝"),
        ],
        "3 · Grow": [
            st.Page(PAGES / "search_console.py", title="Search Console", icon="📶"),
            st.Page(PAGES / "ranks.py", title="Rank Tracking", icon="📈"),
            st.Page(PAGES / "competitors.py", title="Site & Competitors", icon="🥊"),
        ],
        "Setup": [st.Page(PAGES / "settings.py", title="Settings", icon="⚙️")],
    }
)
sidebar_status()
nav.run()
