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

st.set_page_config(page_title="ContentFetch", page_icon="📰", layout="wide")
bootstrap()

# Not "pages": Streamlit would also list that folder in the sidebar by file name.
PAGES = Path(__file__).parent / "views"
nav = st.navigation(
    [
        st.Page(PAGES / "keywords.py", title="Keyword Research", icon="🔑"),
        st.Page(PAGES / "plan.py", title="Content Plan", icon="📅"),
        st.Page(PAGES / "new_search.py", title="New Search", icon="🔎", default=True),
        st.Page(PAGES / "results.py", title="Results", icon="📊"),
        st.Page(PAGES / "write.py", title="Write Article", icon="✍️"),
        st.Page(PAGES / "drafts.py", title="Drafts", icon="📝"),
        st.Page(PAGES / "ranks.py", title="Rank Tracking", icon="📈"),
        st.Page(PAGES / "competitors.py", title="Site & Competitors", icon="🥊"),
        st.Page(PAGES / "library.py", title="Library", icon="📚"),
        st.Page(PAGES / "export.py", title="Export", icon="📦"),
        st.Page(PAGES / "batch.py", title="Batch Mode", icon="🗂️"),
        st.Page(PAGES / "settings.py", title="Settings", icon="⚙️"),
    ]
)
nav.run()
