"""Export: re-export a search in other formats; download the folder as a ZIP."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from contentfetch.app.state import engine
from contentfetch.app.ui import open_in_finder, pick_search
from contentfetch.config import ALL_FORMATS, FORMAT_LABELS, get_config
from contentfetch.core.jobs.queue import active_job_for_search
from contentfetch.core.library import zip_folder
from contentfetch.core.save.filenames import slugify
from contentfetch.core.save.saver import refresh_index_files, save_articles

st.title("📦 Export")

search = pick_search("export-search")
if search is None or search.id is None:
    st.info("No searches yet.")
    st.stop()
if not search.n_saved or not search.folder_path:
    st.info("This search has no saved articles yet. Save some on the **Results** page first.")
    st.stop()

folder = Path(search.folder_path)
st.write(f"**{search.n_saved}** saved articles in")
c1, c2 = st.columns([1, 4])
if c1.button("📂 Open folder"):
    open_in_finder(folder)
c2.code(str(folder), language=None)

busy = active_job_for_search(engine(), search.id) is not None

st.subheader("Re-export in other formats")
st.caption(
    "Writes the saved articles again in the formats you pick. Existing files are never "
    "overwritten: depending on Settings, new copies get a -2 suffix or are skipped."
)
existing = {p.suffix.lstrip(".") for p in (folder / "articles").glob("*") if p.is_file()}
default = [f for f in ALL_FORMATS if f not in existing and not f.startswith("merged")][:1]
formats = st.multiselect(
    "Formats", list(ALL_FORMATS), default=default, format_func=lambda f: FORMAT_LABELS[f]
)
if st.button("Export", type="primary", disabled=not formats or busy):
    with st.spinner("Writing files…"):
        save_articles(engine(), search.id, get_config(), formats=formats, reexport=True)
    st.success("Done.")
    st.rerun()
if busy:
    st.caption("A job is running for this search; export is available when it finishes.")

st.subheader("Download")
c1, c2 = st.columns(2)
if c1.button("Prepare ZIP"):
    with st.spinner("Zipping…"):
        st.session_state[f"zip-{search.id}"] = zip_folder(folder)
data = st.session_state.get(f"zip-{search.id}")
if data:
    c2.download_button(
        f"⬇️ Download ZIP ({len(data) / 1_000_000:.1f} MB)",
        data=data,
        file_name=f"{folder.name or slugify(search.primary_keyword)}.zip",
        mime="application/zip",
        type="primary",
    )

st.subheader("Maintenance")
if st.button("Regenerate index files and report"):
    refresh_index_files(engine(), search.id)
    st.success("index.csv, index.json, skipped.csv and search_report.md regenerated.")
