"""Draft view shared by the Write Article page and the Drafts page."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from contentfetch.app.state import engine
from contentfetch.app.ui import open_in_finder
from contentfetch.config import get_config, get_secrets
from contentfetch.core.write.brief import build_brief
from contentfetch.core.write.claude import MODELS, ArticleStream, WriterError, make_client
from contentfetch.core.write.drafts import article_sources, delete_draft, save_draft
from contentfetch.core.write.prompts import build_revision_message, build_revision_prompt
from contentfetch.db.models import Draft, Search

VERDICT = {
    "ok": "✅ Original",
    "review": "⚠️ Some phrases are close to a source: check the highlighted passages",
    "too_close": "❌ Too close to a source: rewrite the highlighted passages",
}


def rewrite_box(d: Draft, search: Search) -> None:
    """Comments → Claude rewrites the draft → saved as a new version (the old one stays)."""
    assert d.id is not None
    cfg = get_config()
    api_key = get_secrets().get("anthropic")
    with st.form(key=f"rewrite-form-{d.id}"):
        comments = st.text_area(
            "What to change (comments, corrections, text to add or remove)", height=160,
            placeholder="напр.: Скороти вступ до 2 речень. У розділі про строки додай таблицю. "
            "Тон більш простий, звертайся на «ви». Прибери абзац про штрафи ТЦК.",
        )  # fmt: skip
        with_sources = st.checkbox(
            "Give Claude the sources again (only if your comments ask for new facts; costs more)"
        )
        go = st.form_submit_button("✍️ Rewrite with Claude", type="primary", disabled=not api_key)
    if not go:
        st.caption("The new version is saved as a separate draft; this one is kept.")
        return
    if not comments.strip():
        st.warning("Write at least one comment.")
        return
    assert api_key
    sources = article_sources(engine(), d.source_ids)
    brief = build_brief(d.keyword, sources) if with_sources else None
    article = (
        f"Meta title: {d.meta_title}\nMeta description: {d.meta_description}\n\n{d.markdown}"
        if d.meta_title or d.meta_description
        else d.markdown
    )
    stream = ArticleStream(
        make_client(api_key), model=cfg.writer.model, effort=cfg.writer.effort,
        max_tokens=cfg.writer.max_tokens,
        system=build_revision_prompt(d.language, cfg.writer.meta, with_sources),
        user=build_revision_message(article, comments, brief, cfg.writer.max_words_per_source),
    )  # fmt: skip
    st.info("Claude is rewriting the article. This usually takes 1–2 minutes.")
    try:
        with st.container(border=True):
            st.write_stream(stream)
    except WriterError as e:
        st.error(str(e))
        return
    result = stream.result
    if result is None or not result.text:
        st.error("Claude returned no text. Try again.")
        return
    new = save_draft(
        engine(), cfg, search,
        Draft(
            search_id=d.search_id, keyword=d.keyword, language=d.language, template=d.template,
            notes=d.notes, angle=d.angle, model=result.model, source_ids=d.source_ids,
            markdown=result.text, input_tokens=result.input_tokens,
            output_tokens=result.output_tokens, cost_usd=result.cost_usd,
            revision_of=d.id, comments=comments,
        ),
        sources,
    )  # fmt: skip
    o = new.originality
    st.success(
        f"New version saved as {Path(new.path or '').name} · cost ${result.cost_usd:.2f} · "
        f"{VERDICT.get(str(o.get('verdict')), '')} (max overlap {o.get('max_percent')}%)"
    )
    md_path = Path(new.path or "")
    if md_path.with_suffix(".docx").exists():
        st.download_button(
            "⬇️ Download .docx", md_path.with_suffix(".docx").read_bytes(),
            file_name=md_path.with_suffix(".docx").name, on_click="ignore", type="primary",
            key=f"dl-new-{new.id}",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )  # fmt: skip
    st.caption("Reload the page to see the new version at the top of the Drafts list.")


def render_draft(d: Draft, search: Search, show_search: bool = False) -> None:
    """One draft: meta, originality, research trace, preview/edit/rewrite, downloads."""
    cfg = get_config()
    o = d.originality or {}
    label = (
        f"#{d.id} · {d.title or d.keyword} · {d.language} · {d.created_at.astimezone():%Y-%m-%d %H:%M} · "
        f"{VERDICT.get(str(o.get('verdict')), '?').split(':')[0]}"
        + (f" · rewrite of #{d.revision_of}" if d.revision_of else "")
    )
    if show_search:
        label += f" · search: {search.primary_keyword}"
    with st.expander(label, expanded=bool(st.session_state.get(f"rewrite-open-{d.id}"))):
        st.caption(
            f"{d.template} · {MODELS.get(d.model, (d.model,))[0]} · "
            f"{o.get('words', 0)} words · cost ${d.cost_usd:.2f} · {len(d.source_ids)} sources"
            f" · {d.searches} web searches"
        )
        if d.search_queries or d.found_pages:
            with st.popover("🔎 Research: searches and pages used"):
                if d.search_queries:
                    st.markdown("**Searches:**  \n" + "  \n".join(d.search_queries))
                if d.found_pages:
                    st.markdown("**Pages:**")
                    for page in d.found_pages:
                        st.markdown(
                            f"- [{page.get('title') or page.get('url')}]({page.get('url')})"
                        )
        if d.meta_title or d.meta_description:
            st.markdown(
                f"**Meta title** ({len(d.meta_title)} chars): {d.meta_title}  \n"
                f"**Meta description** ({len(d.meta_description)} chars): "
                f"{d.meta_description}"
            )
        st.markdown(
            f"**Originality:** {VERDICT.get(str(o.get('verdict')), 'not checked')}  \n"
            f"Max overlap with one source: **{o.get('max_percent', 0)}%** "
            f"(limit {cfg.writer.max_overlap_percent:g}%) · with all sources: "
            f"{o.get('total_percent', 0)}%"
        )
        per = o.get("per_source") or []
        if per:
            st.dataframe(
                pd.DataFrame(per)[["n", "percent", "title", "url"]],
                hide_index=True, width="stretch",
            )  # fmt: skip
        passages = o.get("passages") or []
        if passages:
            st.markdown("**Phrases repeated word for word from sources:**")
            for p in passages:
                st.markdown(f"> {p}")
        view, edit = st.tabs(["Preview", "Edit"])
        with view:
            st.markdown(d.markdown)
        with edit:
            new_md = st.text_area(
                "Markdown", d.markdown, height=500, key=f"draft-md-{d.id}",
                label_visibility="collapsed",
            )  # fmt: skip
            if st.button("💾 Save edits and re-check", key=f"draft-save-{d.id}"):
                d.markdown = new_md
                save_draft(engine(), cfg, search, d, article_sources(engine(), d.source_ids))
                st.toast("Saved and re-checked")
                st.rerun()
        open_key = f"rewrite-open-{d.id}"
        c1, c2, c3, c4, c5 = st.columns([1, 1, 2, 1.4, 1.4])
        md_path = Path(d.path) if d.path else None
        if md_path and md_path.exists():
            c1.download_button(
                "⬇️ .md", md_path.read_bytes(), file_name=md_path.name,
                mime="text/markdown", key=f"dl-md-{d.id}", on_click="ignore",
            )  # fmt: skip
            docx = md_path.with_suffix(".docx")
            if docx.exists():
                c2.download_button(
                    "⬇️ .docx", docx.read_bytes(), file_name=docx.name,
                    key=f"dl-docx-{d.id}", on_click="ignore",
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )  # fmt: skip
        if c3.button(
            "✖ Close corrections" if st.session_state.get(open_key) else "✍️ Rewrite with corrections",
            key=f"rewrite-toggle-{d.id}", type="primary",
            help="Write what to change; Claude rewrites the text and saves it as a new version.",
        ):  # fmt: skip
            st.session_state[open_key] = not st.session_state.get(open_key, False)
            st.rerun()
        if md_path and md_path.exists() and c4.button("📂 Show in Finder", key=f"finder-{d.id}"):
            open_in_finder(md_path, reveal=True)
        if c5.button("Remove from list", key=f"rm-draft-{d.id}",
                     help="Removes it from the app; the files stay on disk."):  # fmt: skip
            assert d.id is not None
            delete_draft(engine(), d.id)
            st.rerun()
        if st.session_state.get(open_key):
            st.markdown("#### ✍️ Your corrections")
            rewrite_box(d, search)
