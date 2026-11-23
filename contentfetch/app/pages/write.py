"""Write Article: a content brief from chosen articles, then a new article written by Claude."""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.state import engine
from contentfetch.app.ui import open_in_finder, pick_search
from contentfetch.config import get_config, get_secrets
from contentfetch.core.write.brief import build_brief, render_brief
from contentfetch.core.write.claude import (
    MODELS,
    ArticleStream,
    WriterError,
    cost_usd,
    estimate_tokens,
    make_client,
)
from contentfetch.core.write.drafts import (
    article_sources,
    delete_draft,
    list_drafts,
    save_draft,
)
from contentfetch.core.write.prompts import (
    Company,
    PromptOptions,
    build_revision_message,
    build_revision_prompt,
    build_system_prompt,
    build_user_message,
)
from contentfetch.db.models import Article, Draft, Search, SearchStatus

VERDICT = {
    "ok": "✅ Original",
    "review": "⚠️ Some phrases are close to a source: check the highlighted passages",
    "too_close": "❌ Too close to a source: rewrite the highlighted passages",
}

st.title("✍️ Write Article")
st.caption(
    "Pick gathered articles as material. Claude writes one new article from them in your "
    "chosen language, then the app checks it for phrases copied from the sources."
)

cfg = get_config()
api_key = get_secrets().get("anthropic")
if not api_key:
    st.warning(
        "Add your Claude API key in **Settings → Writing** to write here. Without it you can "
        "still build the brief and copy the prompt."
    )

search = pick_search("write-search", statuses=(SearchStatus.READY, SearchStatus.DONE))
if search is None:
    st.info("No finished searches yet. Run one on the **New Search** page first.")
    st.stop()
assert search.id is not None
sid = search.id

with Session(engine()) as s:
    arts = list(
        s.exec(
            select(Article)
            .where(Article.search_id == sid, col(Article.duplicate_of).is_(None))
            .order_by(col(Article.rank))
        ).all()
    )
drafts = list_drafts(engine(), sid)

tab_new, tab_drafts = st.tabs(["New article", f"Drafts ({len(drafts)})"])


# --------------------------------------------------------------------------- new article
def _new_article(search: Search, sid: int) -> None:
    if not arts:
        st.write("This search has no extracted articles.")
        return

    st.subheader("1. Sources")
    default_n = min(8, cfg.writer.max_sources)
    df = pd.DataFrame(
        [
            {
                "use": i < default_n,
                "rank": a.rank,
                "score": round(a.score, 1),
                "title": a.title,
                "site": a.site_name or a.domain,
                "lang": a.language,
                "words": a.word_count,
                "id": a.id,
            }
            for i, a in enumerate(arts)
        ]
    )
    edited = st.data_editor(
        df,
        key=f"write-src-{sid}",
        hide_index=True,
        width="stretch",
        disabled=[c for c in df.columns if c != "use"],
        column_config={
            "use": st.column_config.CheckboxColumn("Use", width="small"),
            "id": None,
            "title": st.column_config.TextColumn("Title", width="large"),
        },
    )
    chosen_ids = [int(r["id"]) for _, r in edited.iterrows() if r["use"]]
    if len(chosen_ids) > cfg.writer.max_sources:
        st.error(
            f"Pick at most {cfg.writer.max_sources} sources (Settings → Writing changes the limit)."
        )
        return
    if not chosen_ids:
        st.info("Tick at least one article to use as material.")
        return
    st.caption(f"{len(chosen_ids)} sources selected. 5–8 good articles usually work best.")

    sources = article_sources(engine(), chosen_ids)

    st.subheader("2. Article settings")
    lang_codes = list(cfg.languages)
    c1, c2, c3 = st.columns([1, 2, 1])
    language = c1.selectbox(
        "Write in",
        lang_codes,
        index=lang_codes.index(search.language) if search.language in lang_codes else 0,
        format_func=lambda c: cfg.languages.get(c, c),
        key=f"write-lang-{sid}",
    )
    templates = cfg.writer.templates
    tpl_names = [t.name for t in templates] + ["(no template)"]
    tpl_name = c2.selectbox(
        "Article type (prompt template)", tpl_names, key=f"write-tpl-{sid}",
        help="Edit or add templates in Settings → Writing.",
    )  # fmt: skip
    template = next((t.instructions for t in templates if t.name == tpl_name), "")
    default_kw = (search.keyword_variants or {}).get(language) or search.primary_keyword
    keyword = st.text_input("Main keyword", default_kw, key=f"write-kw-{sid}-{language}")
    brief = build_brief(keyword or search.primary_keyword, sources)
    words = c3.number_input(
        "Length (words)", 200, 6000, brief.target_words, step=100, key=f"write-words-{sid}",
        help="Suggested from the length of the chosen sources.",
    )  # fmt: skip
    suggested = [
        q
        for q in dict.fromkeys(
            [*search.secondary_keywords, *(search.custom_queries or []),
             *(search.keyword_variants or {}).values()]
        )
        if q.strip() and q.strip().lower() != (keyword or "").strip().lower()
        and not re.match(r"^(uk|ru|en):", q.strip())
    ]  # fmt: skip
    seo_txt = st.text_area(
        "SEO keys (one per line; the main keyword is added automatically)",
        "\n".join(suggested), key=f"write-seo-{sid}-{language}", height=100,
        help="Extra phrases to use 1–2 times each. Prefilled from your secondary keywords and "
        "own queries; add phrases from your SEO tool.",
    )  # fmt: skip
    seo_keys = [k.strip() for k in seo_txt.splitlines() if k.strip()]
    wr = cfg.writer
    with st.expander("🏢 Company, author and our cases (E-E-A-T)", expanded=not wr.cases):
        st.caption(
            "Defaults come from Settings → Writing; changes here apply to this article only."
        )
        about = st.text_area("About the company (for the call to action)", wr.company_about,
                             key=f"write-about-{sid}")  # fmt: skip
        author = st.text_input("Author / expert", wr.author, key=f"write-author-{sid}",
                               placeholder="Адвокат …, … років практики у військовому праві")  # fmt: skip
        cases = st.text_area(
            "Our cases (real examples of our work; Claude uses only what is written here)",
            wr.cases, key=f"write-cases-{sid}", height=120,
            placeholder="Клієнта визнали непридатним за пунктом «а» статті 74, але ТЦК не "
            "вніс дані до реєстру. Ми подали позов; суд зобовʼязав… (без персональних даних)",
        )  # fmt: skip
        style_sample = st.text_area("Sample of our text, for the tone (optional)",
                                    wr.style_sample, key=f"write-style-{sid}")  # fmt: skip
    notes = st.text_area(
        "Your notes for Claude (optional)",
        key=f"write-notes-{sid}",
        placeholder="e.g. Ми продаємо кавові зерна, згадай доставку по Україні. Тон дружній, "
        "звертайся на «ви».",
    )
    angle = st.text_area(
        "Your angle and own material (optional, makes the article more unique)",
        key=f"write-angle-{sid}",
        placeholder="e.g. Пишемо від імені адвоката, який веде такі справи з 2023 року. "
        "Наш досвід: суди частіше скасовують постанови ВЛК, коли не було обстеження у "
        "профільного лікаря. Додай чекліст документів.",
        help="Your viewpoint, experience, cases, prices or data. Claude builds the article "
        "around this and does not invent details beyond it.",
    )
    c1, c2 = st.columns([3, 1])
    research = c1.checkbox(
        "🔎 Research the topic on the web while writing",
        value=cfg.writer.research,
        key=f"write-research-{sid}",
        help="Claude checks laws, numbers and dates, finds recent changes and covers what "
        "the sources miss. Adds about $0.01 per search plus the pages it reads.",
    )
    max_searches = c2.number_input(
        "Max searches", 1, 20, cfg.writer.max_searches, key=f"write-maxs-{sid}",
        disabled=not research,
    )  # fmt: skip
    c1, c2 = st.columns([3, 1])
    add_sources = c1.checkbox("Add a list of sources at the end", value=False)
    per_source = c2.number_input(
        "Words used per source", 0, 20000, cfg.writer.max_words_per_source, step=250,
        key=f"write-wps-{sid}",
        help="Long sources are the main cost. Each source is cut at a paragraph end after "
        "this many words (0 = whole text). Links and images are left out.",
    )  # fmt: skip

    with st.expander("📋 Content brief (no AI)"):
        brief_md = render_brief(brief)
        st.markdown(brief_md)
        st.download_button(
            "Download brief (.md)", brief_md, file_name="brief.md", mime="text/markdown"
        )

    system = build_system_prompt(
        PromptOptions(
            language=language, keyword=keyword, template=template, words=int(words),
            add_sources=add_sources, notes=notes, angle=angle, research=research,
            max_searches=int(max_searches), seo_keys=seo_keys, key_terms=brief.key_terms[:12],
            company=Company(about=about, author=author, cases=cases, style_sample=style_sample),
            meta=wr.meta, faq=wr.faq,
        )
    )  # fmt: skip
    user = build_user_message(brief, int(per_source))
    with st.expander("Prompt that will be sent (copy it to use in claude.ai instead)"):
        st.code(system + "\n\n" + user, language="markdown", wrap_lines=True, height=300)

    model = cfg.writer.model
    in_tok = estimate_tokens(system + user)
    out_tok = int(words * 2.2) + 3000  # article (Cyrillic ≈ 2 tokens per word) + thinking
    if research:
        # Round 1 writes the input to the cache; each search adds a round that re-reads it
        # from the cache (cheap) plus the new search results (~6k tokens each).
        n = int(max_searches)
        out_tok += 2000

        def _cost(searches: int) -> float:
            return cost_usd(model, searches * 6000, out_tok, searches,
                            cache_write=in_tok, cache_read=in_tok * searches)  # fmt: skip

        price = f"${_cost(max(1, n // 2)):.2f}–{_cost(n):.2f}"
    else:
        price = f"${cost_usd(model, in_tok, out_tok):.2f}"
    st.caption(
        f"Model: {MODELS.get(model, (model,))[0]} · about {in_tok:,} input tokens · "
        f"estimated cost ≈ {price}. Cheaper: fewer sources, fewer words per source, research "
        "off, or Sonnet/Haiku in Settings → Writing."
    )

    if st.button("✍️ Write with Claude", type="primary", disabled=not api_key):
        assert api_key
        stream = ArticleStream(
            make_client(api_key), model=model, effort=cfg.writer.effort,
            max_tokens=cfg.writer.max_tokens, system=system, user=user,
            research=research, max_searches=int(max_searches),
        )  # fmt: skip
        st.info(
            "Claude is researching, then writing. This usually takes 2–5 minutes."
            if research
            else "Claude is thinking, then writing. This usually takes 1–3 minutes."
        )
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
        draft = save_draft(
            engine(), cfg, search,
            Draft(
                search_id=sid, keyword=keyword, language=language, template=tpl_name,
                notes=notes, model=result.model, source_ids=chosen_ids, markdown=result.text,
                input_tokens=result.input_tokens, output_tokens=result.output_tokens,
                cost_usd=result.cost_usd, angle=angle, searches=result.searches,
                search_queries=result.search_queries, found_pages=result.found_pages,
            ),
            sources,
        )  # fmt: skip
        if result.truncated:
            st.warning("The article hit the length limit and may be cut off at the end.")
        o = draft.originality
        st.success(
            f"Saved as {Path(draft.path or '').name} · cost ${result.cost_usd:.2f} · "
            f"{result.searches} web searches · "
            f"{VERDICT.get(str(o.get('verdict')), '')} (max overlap {o.get('max_percent')}%)"
        )
        md_path = Path(draft.path or "")
        d1, d2, _ = st.columns([1, 1, 3])
        if md_path.with_suffix(".docx").exists():
            d1.download_button(
                "⬇️ Download .docx", md_path.with_suffix(".docx").read_bytes(),
                file_name=md_path.with_suffix(".docx").name, on_click="ignore", type="primary",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )  # fmt: skip
        if md_path.exists():
            d2.download_button(
                "⬇️ Download .md", md_path.read_bytes(), file_name=md_path.name,
                mime="text/markdown", on_click="ignore",
            )  # fmt: skip
        st.caption("Open the **Drafts** tab to review, edit and re-check it.")


with tab_new:
    _new_article(search, sid)


def _rewrite_box(d: Draft, search: Search, sid: int) -> None:
    """Comments → Claude rewrites the draft → saved as a new version (the old one stays)."""
    assert d.id is not None
    with st.form(key=f"rewrite-form-{d.id}"):
        comments = st.text_area(
            "Your comments", height=160,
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
            search_id=sid, keyword=d.keyword, language=d.language, template=d.template,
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


# --------------------------------------------------------------------------- drafts
with tab_drafts:
    if not drafts:
        st.write("No drafts for this search yet.")
    for d in drafts:
        o = d.originality or {}
        label = (
            f"#{d.id} · {d.title or d.keyword} · {d.language} · {d.created_at.astimezone():%Y-%m-%d %H:%M} · "
            f"{VERDICT.get(str(o.get('verdict')), '?').split(':')[0]}"
            + (f" · rewrite of #{d.revision_of}" if d.revision_of else "")
        )
        with st.expander(label):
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
            view, edit, redo = st.tabs(["Preview", "Edit", "✍️ Rewrite with my comments"])
            with redo:
                _rewrite_box(d, search, sid)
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
            c1, c2, c3, c4 = st.columns(4)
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
                if c3.button("📂 Show in Finder", key=f"finder-{d.id}"):
                    open_in_finder(md_path, reveal=True)
            if c4.button("Remove from list", key=f"rm-draft-{d.id}",
                         help="Removes it from the app; the files stay on disk."):  # fmt: skip
                assert d.id is not None
                delete_draft(engine(), d.id)
                st.rerun()
