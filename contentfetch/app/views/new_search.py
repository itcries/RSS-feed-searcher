"""New Search: inputs, Start, live progress."""

from __future__ import annotations

import re

import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import progress_panel, search_label, searxng_warning, wait_briefly
from contentfetch.config import (
    ALL_FORMATS,
    FORMAT_LABELS,
    MAX_MIN_WORDS,
    get_config,
    get_secrets,
)
from contentfetch.core.jobs.queue import enqueue
from contentfetch.core.pipeline import create_search
from contentfetch.core.search import available_providers
from contentfetch.core.urls import parse_domain_list
from contentfetch.db.models import Search

cfg = get_config()
d = cfg.defaults
DATE_LABELS: dict[str, str] = {
    "any": "Any time",
    "year": "Past year",
    "month": "Past month",
    "week": "Past week",
}

st.title("🔎 Find Sources")
st.caption(
    "Find articles for your keywords, extract the clean text, rank them and save them as files."
)
searxng_warning()

with st.form("new_search", border=True):
    langs = list(cfg.languages)
    languages = st.multiselect(
        "Article languages (the first one is preferred when a site has both versions)",
        langs,
        default=[x for x in d.languages if x in langs] or langs[:1],
        format_func=lambda k: f"{cfg.languages[k]} ({k})",
    )
    primary = st.text_input(
        "Keyword (in the first language) * required unless you write your own queries below",
        placeholder="напр. як заварити каву",
    )
    secondary = st.text_input(
        "Secondary keywords (optional, comma-separated)", placeholder="напр. помел, пропорції"
    )
    with st.expander(
        "The same keyword in other languages (recommended for Russian)", expanded=True
    ):
        st.caption(
            "No automatic translation: type the keyword the way people search in that language. "
            "Used for that language's queries and for ranking. Empty = the keyword above is "
            "searched as-is in that language."
        )
        vcols = st.columns(len(langs))
        variants = {
            k: vcols[i].text_input(f"{cfg.languages[k]} ({k})", key=f"variant-{k}",
                                   placeholder="напр. как заварить кофе" if k == "ru" else "")
            for i, k in enumerate(langs)
        }  # fmt: skip
    with st.expander("Your own search queries (optional)"):
        st.caption(
            "One query per line, sent to the search engine exactly as written, e.g. "
            '`найкращі кавоварки для дому 2026 відгуки` or `"ріжкова кавоварка" site:rozetka.com.ua`. '
            "The language is detected from the letters (і/ї/є → Ukrainian, ы/э/ъ → Russian); "
            "start a line with `ru:` or `uk:` to set it yourself. Your queries also count for ranking."
        )
        custom_text = st.text_area(
            "Queries", height=120, label_visibility="collapsed",
            placeholder="як обрати кавоварку для офісу\nru: лучшие кофеварки для дома 2026",
        )  # fmt: skip
        only_custom = st.checkbox(
            "Use only my queries (no automatic keyword variants)",
            help="Off: your queries run first, then the automatic ones built from the keyword.",
        )
    ukrainian_only = st.checkbox(
        "Ukrainian sites only (.ua domains + the Ukrainian sites list in Settings)",
        value=d.ukrainian_sites_only,
    )
    c1, c3 = st.columns(2)
    region = c1.text_input(
        "Region (country code, optional)", value=d.region, max_chars=2, placeholder="UA"
    )
    date_filter = c3.selectbox(
        "Published",
        list(DATE_LABELS),
        index=list(DATE_LABELS).index(d.date_filter),
        format_func=lambda k: DATE_LABELS[k],
    )
    c4, c5, c6 = st.columns(3)
    max_articles = c4.number_input("Articles to save", 1, 500, d.max_articles)
    min_words = c5.number_input(
        "Skip pages shorter than (words)", 0, MAX_MIN_WORDS, min(d.min_words, MAX_MIN_WORDS), step=50,
        help="Length of the pages to read, not of your article (that is set on the Write page). "
        "Keep it low: short lawyers' pages often answer best.",
    )  # fmt: skip
    providers = available_providers(get_secrets())
    provider = c6.selectbox(
        "Search provider",
        providers,
        index=providers.index(cfg.search.provider) if cfg.search.provider in providers else 0,
        help="API providers appear here once their key is set in Settings.",
    )
    with st.expander("Domain filters (optional)"):
        dc1, dc2 = st.columns(2)
        include = dc1.text_area(
            "Only these domains", placeholder="example.com\nblog.example.org", height=100
        )
        blocked = dc2.text_area("Never these domains", placeholder="pinterest.com", height=100)
    formats = st.multiselect(
        "Save as",
        list(ALL_FORMATS),
        default=list(d.formats),
        format_func=lambda f: FORMAT_LABELS[f],
    )
    output_dir = st.text_input("Output folder", value=d.output_dir)
    auto_save = st.checkbox(
        "Auto-save the top results (skip manual review)",
        value=d.auto_save,
        help="Off: you review and pick articles on the Results page before anything is saved.",
    )
    submitted = st.form_submit_button("Start", type="primary", width="stretch")

if submitted:
    errors = []
    custom_queries = [" ".join(q.split()) for q in custom_text.splitlines() if q.strip()]
    if not primary.strip() and not custom_queries:
        errors.append("Enter a keyword or at least one search query.")
    if len(custom_queries) > 30:
        errors.append("Up to 30 own queries per search.")
    if not languages:
        errors.append("Pick at least one article language.")
    if not formats:
        errors.append("Pick at least one output format.")
    if region and not region.isalpha():
        errors.append("Region must be a 2-letter country code, e.g. US or UA.")
    for e in errors:
        st.error(e)
    if not errors:
        search = create_search(
            engine(),
            # Without a keyword, the first query names the search and its folder.
            primary_keyword=" ".join(primary.split())
            or re.sub(r"^[a-z]{2}\s*:\s*", "", custom_queries[0], flags=re.I),
            custom_queries=custom_queries,
            only_custom_queries=bool(custom_queries and (only_custom or not primary.strip())),
            secondary_keywords=[s.strip() for s in secondary.split(",") if s.strip()],
            language=languages[0] if languages else d.language,
            languages=languages,
            keyword_variants={
                k: " ".join(v.split())
                for k, v in variants.items()
                if v.strip() and k in languages and k != (languages[0] if languages else "")
            },
            ukrainian_only=ukrainian_only,
            region=region.upper().strip(),
            max_articles=int(max_articles),
            date_filter=date_filter,
            min_words=int(min_words),
            include_domains=parse_domain_list(include),
            blocked_domains=parse_domain_list(blocked),
            formats=formats,
            output_dir=output_dir.strip() or d.output_dir,
            auto_save=auto_save,
            provider=provider,
        )
        assert search.id is not None
        enqueue(engine(), search.id)
        st.session_state["current_search_id"] = search.id
        st.toast(f"Started search #{search.id}")
        wait_briefly()

current = st.session_state.get("current_search_id")
if current:
    st.subheader("Progress")
    progress_panel(int(current))

with Session(engine()) as s:
    recent = s.exec(select(Search).order_by(col(Search.id).desc()).limit(8)).all()
if recent:
    st.subheader("Recent searches")
    for r in recent:
        cols = st.columns([5, 1])
        cols[0].write(search_label(r))
        if cols[1].button("Show", key=f"show-{r.id}"):
            st.session_state["current_search_id"] = r.id
            st.rerun()
