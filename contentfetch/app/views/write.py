"""Write Article: a content brief from chosen articles, then a new article written by Claude."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.drafts_ui import VERDICT, render_draft
from contentfetch.app.state import engine
from contentfetch.app.ui import pick_search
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
    list_drafts,
    save_draft,
)
from contentfetch.core.write.prompts import (
    Company,
    PromptOptions,
    build_chat_prompt,
    build_system_prompt,
    build_user_message,
)
from contentfetch.core.write.service import internal_links
from contentfetch.db.models import Article, Draft, Search, SearchStatus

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
    _combine_box(search, sid, chosen_ids)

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
        strengths = st.text_area(
            "Our strengths (only true, checkable things)", wr.strengths,
            key=f"write-strengths-{sid}",
            placeholder="напр.: адвокати, які спеціалізуються лише на військовому праві; "
            "онлайн-консультації по всій Україні; супровід від скарги до суду",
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

    links = internal_links(
        engine(), cfg, f"{keyword} " + " ".join(i.heading for i in brief.outline[:10])
    )
    if links:
        with st.expander(f"🔗 Internal links Claude may add ({len(links)} of our pages)"):
            for title, url in links:
                st.markdown(f"- [{title}]({url})")
    system = build_system_prompt(
        PromptOptions(
            language=language, keyword=keyword, template=template, words=int(words),
            add_sources=add_sources, notes=notes, angle=angle, research=research,
            max_searches=int(max_searches), seo_keys=seo_keys, lsi=brief.lsi_phrases,
            internal_links=links,
            company=Company(about=about, strengths=strengths, author=author, cases=cases,
                            style_sample=style_sample),
            meta=wr.meta, faq=wr.faq,
            examples=wr.examples,
        )
    )  # fmt: skip
    user = build_user_message(brief, int(per_source))

    st.subheader("3. Write")
    mode = st.radio(
        "How to write", ["chat", "api"], horizontal=True, key=f"write-mode-{sid}",
        format_func=lambda m: {"chat": "📋 Copy the prompt to Claude chat (uses your Claude plan)",
                               "api": "🤖 Claude API (automatic, paid per use)"}[m],
    )  # fmt: skip
    if mode == "chat":
        _chat_mode(search, sid, brief, system, keyword, language, tpl_name, notes, angle,
                   chosen_ids, seo_keys, sources)  # fmt: skip
        return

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
                seo_keys=seo_keys, lsi=brief.lsi_phrases,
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


def _combine_box(search: Search, sid: int, chosen_ids: list[int]) -> None:
    """The selected articles in one file (Markdown or Word), in the table's order."""
    from datetime import UTC, datetime

    from contentfetch.core.save import writers
    from contentfetch.core.save.saver import to_data

    c1, c2, c3 = st.columns([2, 1, 1])
    if not c1.button(f"📦 One file from the {len(chosen_ids)} selected articles",
                     key=f"combine-{sid}",
                     help="All selected articles with a contents list, each with its title, "
                     "site, date, link and full text."):  # fmt: skip
        return
    with Session(engine()) as s:
        rows = {a.id: a for a in s.exec(select(Article).where(col(Article.id).in_(chosen_ids)))}
    data = []
    for n, i in enumerate(chosen_ids, start=1):
        a = rows.get(i)
        if a is not None:
            d = to_data(a)
            d.number = n
            data.append(d)
    title = f"{search.primary_keyword}: {len(data)} статей"
    md = writers.render_merged_markdown(title, data, datetime.now(UTC))
    slug = re.sub(r"[^\w]+", "-", search.primary_keyword.lower()).strip("-")[:60] or "articles"
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        docx_path = Path(tmp) / "merged.docx"
        writers.write_merged_docx(title, data, docx_path)
        docx_bytes = docx_path.read_bytes()
    c2.download_button("⬇️ Markdown (.md)", md, file_name=f"{slug}-articles.md",
                       mime="text/markdown", on_click="ignore", key=f"combine-md-{sid}",
                       type="primary")  # fmt: skip
    c3.download_button(
        "⬇️ Word (.docx)", docx_bytes, file_name=f"{slug}-articles.docx", on_click="ignore",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        key=f"combine-docx-{sid}",
    )  # fmt: skip
    st.caption(f"{len(data)} articles · {sum(x.word_count for x in data):,} words in total.")


def _chat_mode(search: Search, sid: int, brief: Any, system: str, keyword: str, language: str,
               tpl_name: str, notes: str, angle: str, chosen_ids: list[int], seo_keys: list[str],
               sources: Any) -> None:  # fmt: skip
    """Prompt to copy into claude.ai, then paste the answer back to save it as a draft."""
    cfg = get_config()
    c1, c2 = st.columns([2, 1])
    chat_words = c2.number_input(
        "Words per source in this prompt", 0, 5000, min(700, cfg.writer.max_words_per_source or 700),
        step=100, key=f"chat-wps-{sid}",
        help="Shorter = the prompt fits Claude chat's limits better. 0 = whole sources.",
    )  # fmt: skip
    prompt = build_chat_prompt(system, build_user_message(brief, int(chat_words)))
    tokens = estimate_tokens(prompt)
    c1.markdown(
        "**1.** Copy the prompt (icon at the top right of the box) or download it as a file.  \n"
        "**2.** In [claude.ai](https://claude.ai/new) start a new chat, paste it (for long "
        "prompts, attach the downloaded file instead) and send. Turn on web search in the chat "
        "if you want Claude to check current laws.  \n"
        "**3.** Copy Claude's whole answer and paste it below → **Save as draft**."
    )
    st.caption(f"About {tokens:,} tokens · {len(prompt):,} characters.")
    st.code(prompt, language="markdown", wrap_lines=True, height=260)
    slug = re.sub(r"[^\w]+", "-", keyword.lower()).strip("-")[:60] or "prompt"
    st.download_button("⬇️ Download the prompt (.md) to attach in Claude", prompt,
                       file_name=f"prompt-{slug}.md", mime="text/markdown", on_click="ignore",
                       key=f"chat-dl-{sid}")  # fmt: skip
    with st.form(key=f"chat-answer-{sid}"):
        answer = st.text_area("Claude's answer (paste the whole text: Meta title, Meta "
                              "description and the article)", height=260)  # fmt: skip
        save = st.form_submit_button("💾 Save as draft", type="primary")
    if save:
        text = answer.strip()
        if len(text.split()) < 50:
            st.warning("Paste Claude's whole answer first.")
            return
        draft = save_draft(
            engine(), cfg, search,
            Draft(search_id=sid, keyword=keyword, language=language, template=tpl_name,
                  notes=notes, angle=angle, model="claude.ai (chat)", source_ids=chosen_ids,
                  markdown=text, cost_usd=0.0, seo_keys=seo_keys, lsi=brief.lsi_phrases),
            sources,
        )  # fmt: skip
        o = draft.originality
        st.success(
            f"Saved as {Path(draft.path or '').name} · "
            f"{VERDICT.get(str(o.get('verdict')), '')} (max overlap {o.get('max_percent')}%). "
            "Open the **Drafts** tab for the SEO checklist, edits and downloads."
        )
        md_path = Path(draft.path or "")
        if md_path.with_suffix(".docx").exists():
            st.download_button(
                "⬇️ Download .docx", md_path.with_suffix(".docx").read_bytes(),
                file_name=md_path.with_suffix(".docx").name, on_click="ignore", type="primary",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                key=f"chat-docx-{draft.id}",
            )  # fmt: skip


with tab_new:
    _new_article(search, sid)


# --------------------------------------------------------------------------- drafts
with tab_drafts:
    if not drafts:
        st.write("No drafts for this search yet.")
    st.caption("All drafts from every search are on the **Drafts** page in the sidebar.")
    for d in drafts:
        render_draft(d, search)
