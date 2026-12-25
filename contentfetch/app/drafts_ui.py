"""Draft view shared by the Write Article page and the Drafts page."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from contentfetch.app.state import engine
from contentfetch.app.ui import open_in_finder
from contentfetch.config import get_config, get_secrets
from contentfetch.core.write import freshness
from contentfetch.core.write.answers import focus_brief
from contentfetch.core.write.brief import build_brief
from contentfetch.core.write.claude import MODELS, ArticleStream, WriterError, make_client
from contentfetch.core.write.drafts import article_sources, delete_draft, save_draft
from contentfetch.core.write.prompts import (
    build_chat_prompt,
    build_revision_message,
    build_revision_prompt,
    build_translation_prompt,
)
from contentfetch.core.write.schema import json_ld, json_ld_script, to_html
from contentfetch.core.write.seo_check import check_draft, fix_instructions, key_usage, score
from contentfetch.db.models import Draft, Search

VERDICT = {
    "ok": "✅ Original",
    "review": "⚠️ Some phrases are close to a source: check the highlighted passages",
    "too_close": "❌ Too close to a source: rewrite the highlighted passages",
}
DRAFT_STATUS = {"draft": "📝 Draft", "reviewed": "👀 Reviewed", "published": "🌐 Published"}
FRESH = {"ok": "✅ Up to date", "update": "⚠️ Needs update", "error": "❌ Check failed"}


def _article_with_meta(d: Draft) -> str:
    if d.meta_title or d.meta_description:
        return f"Meta title: {d.meta_title}\nMeta description: {d.meta_description}\n\n{d.markdown}"
    return d.markdown


def _run_new_version(
    d: Draft, search: Search, system: str, user: str, *, comments: str,
    language: str | None = None, keyword: str | None = None, info: str = "",
) -> None:  # fmt: skip
    """Stream Claude's answer and save it as a new draft version (the old one stays)."""
    cfg = get_config()
    api_key = get_secrets().get("anthropic")
    assert api_key and d.id is not None
    stream = ArticleStream(
        make_client(api_key), model=cfg.writer.model, effort=cfg.writer.effort,
        max_tokens=cfg.writer.max_tokens, system=system, user=user,
    )  # fmt: skip
    st.info(info or "Claude is working on it. This usually takes 1–2 minutes.")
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
    sources = article_sources(engine(), d.source_ids)
    new = save_draft(
        engine(), cfg, search,
        Draft(
            search_id=d.search_id, keyword=keyword or d.keyword, language=language or d.language,
            template=d.template, notes=d.notes, angle=d.angle, model=result.model,
            source_ids=d.source_ids, markdown=result.text, input_tokens=result.input_tokens,
            output_tokens=result.output_tokens, cost_usd=result.cost_usd, revision_of=d.id,
            comments=comments, seo_keys=d.seo_keys if not language else [], lsi=d.lsi,
            plan_item_id=d.plan_item_id,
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
    st.caption("Reload the page to see the new version at the top of the list.")


def _save_chat_version(d: Draft, search: Search, text: str, comments: str) -> Draft:
    """Save Claude chat's answer as a new version (no API cost)."""
    cfg = get_config()
    return save_draft(
        engine(), cfg, search,
        Draft(
            search_id=d.search_id, keyword=d.keyword, language=d.language, template=d.template,
            notes=d.notes, angle=d.angle, model="claude chat", source_ids=d.source_ids,
            markdown=text, revision_of=d.id, comments=comments, seo_keys=d.seo_keys, lsi=d.lsi,
            plan_item_id=d.plan_item_id,
        ),
        article_sources(engine(), d.source_ids),
    )  # fmt: skip


def rewrite_box(d: Draft, search: Search) -> None:
    """Comments → Claude rewrites the draft → saved as a new version.

    Two ways: the API (automatic, paid per use) or a prompt to paste into Claude chat
    (your Claude plan) and paste the answer back.
    """
    assert d.id is not None
    cfg = get_config()
    api_key = get_secrets().get("anthropic")
    with st.form(key=f"rewrite-form-{d.id}"):
        comments = st.text_area(
            "What to change (comments, corrections, text to add or remove)", height=160,
            value=st.session_state.pop(f"rewrite-prefill-{d.id}", ""),
            placeholder="напр.: Скороти вступ до 2 речень. У розділі про строки додай таблицю. "
            "Тон більш простий, звертайся на «ви». Прибери абзац про штрафи ТЦК.",
        )  # fmt: skip
        with_sources = st.checkbox(
            "Give Claude the sources again (only if your comments ask for new facts; costs more)"
        )
        b1, b2 = st.columns(2)
        chat = b1.form_submit_button("📋 Prompt for Claude chat", type="primary",
                                     help="Uses your Claude plan: no API cost.")  # fmt: skip
        go = b2.form_submit_button("✍️ Rewrite with Claude API", disabled=not api_key,
                                   help="Automatic, paid per use.")  # fmt: skip
    if (chat or go) and not comments.strip():
        st.warning("Write at least one comment.")
        return
    if chat or go:
        brief = None
        if with_sources:
            brief = build_brief(d.keyword, article_sources(engine(), d.source_ids))
            # The comments say what new facts are needed: look for answers to them too.
            focus_brief(brief, [*d.seo_keys, comments], cfg.writer.answer_words, cfg.rank)
        system = build_revision_prompt(d.language, cfg.writer.meta, with_sources)
        user = build_revision_message(_article_with_meta(d), comments, brief)
        if go:
            _run_new_version(d, search, system, user, comments=comments,
                             info="Claude is rewriting the article. This usually takes 1–2 minutes.")  # fmt: skip
            return
        st.session_state[f"rewrite-chat-{d.id}"] = (build_chat_prompt(system, user), comments)
    pending = st.session_state.get(f"rewrite-chat-{d.id}")
    if not pending:
        st.caption("The new version is saved as a separate draft; this one is kept.")
        return
    prompt, comments = pending
    st.markdown("**1.** Copy the prompt (the copy icon at the top right) and paste it into a new "
                "Claude chat.")  # fmt: skip
    st.code(prompt, language="markdown", wrap_lines=True, height=200)
    with st.form(key=f"rewrite-chat-form-{d.id}"):
        answer = st.text_area("**2.** Paste Claude's whole answer here", height=200)
        if st.form_submit_button("💾 Save as a new version", type="primary"):
            if not answer.strip():
                st.warning("Paste Claude's answer first.")
                return
            new = _save_chat_version(d, search, answer, comments)
            st.session_state.pop(f"rewrite-chat-{d.id}", None)
            st.success(f"Saved as version #{new.id}. Reload the page to see it at the top.")


def key_table(markdown: str, keys: list[str]) -> None:
    """How often each key is really used in the text; the unused ones are named first."""
    rows = key_usage(markdown, keys)
    unused = [r["key"] for r in rows if not r["exact"]]
    if unused:
        st.warning("No exact match in the text: " + "; ".join(unused))
    st.dataframe(
        [{"": "✅" if r["exact"] else "🟡" if r["diluted"] else "❌", "Key": r["key"],
          "Exact": r["exact"], "Diluted": r["diluted"]} for r in rows],
        hide_index=True, width="stretch",
    )  # fmt: skip


def _seo_panel(d: Draft) -> None:
    cfg = get_config()
    checks = check_draft(d.markdown, d.keyword, d.meta_title, d.meta_description, d.seo_keys,
                         d.lsi, cfg.writer.company_about, cfg.site.url)  # fmt: skip
    sc = score(checks)
    failed = [c for c in checks if not c.ok]
    with st.expander(f"📋 SEO checklist: {sc}/100 · {len(failed)} to fix"):
        for c in checks:
            st.markdown(
                f"{'✅' if c.ok else '❌'} **{c.name}**" + (f" — {c.detail}" if c.detail else "")
            )
        st.markdown("**Keys in the text**")
        key_table(d.markdown, [d.keyword, *(d.seo_keys or [])])
        if failed and st.button("🛠 Fix these with Claude", key=f"seo-fix-{d.id}",
                                help="Opens «Rewrite with corrections» with the fixes filled in: then get a prompt "
                                "for Claude chat (no API cost) or rewrite with the API."):  # fmt: skip
            st.session_state[f"rewrite-prefill-{d.id}"] = fix_instructions(checks)
            st.session_state[f"rewrite-open-{d.id}"] = True
            st.rerun()


def _russian_box(d: Draft, search: Search) -> None:
    cfg = get_config()
    with st.form(key=f"ru-form-{d.id}"):
        kw = st.text_input(
            "Main keyword in Russian", (search.keyword_variants or {}).get("ru", ""),
            placeholder="обжалование решения ВВК", help="How people search for it in Russian.",
        )  # fmt: skip
        go = st.form_submit_button("🇷🇺 Make the Russian version", type="primary",
                                   disabled=not get_secrets().get("anthropic"))  # fmt: skip
    if go:
        if not kw.strip():
            st.warning("Type the Russian keyword.")
            return
        _run_new_version(
            d, search, build_translation_prompt("ru", kw.strip(), cfg.writer.meta),
            "<article>\n" + _article_with_meta(d) + "\n</article>\n\nАдаптуй статтю.",
            comments="Russian version", language="ru", keyword=kw.strip(),
            info="Claude is adapting the article into Russian (1–2 minutes).",
        )  # fmt: skip


def _freshness_panel(d: Draft) -> None:
    assert d.id is not None
    label = FRESH.get(d.fresh_status, "not checked")
    when = f" · {d.fresh_checked_at:%Y-%m-%d}" if d.fresh_checked_at else ""
    with st.expander(f"⚖️ Legal freshness: {label}{when}"):
        refs = freshness.legal_refs(d.markdown)
        st.caption("Checks the laws, orders, deadlines and amounts in the article with web "
                   "search (Claude API, about $0.05–0.15).")  # fmt: skip
        if refs:
            st.markdown("**References found:** " + "; ".join(refs[:15]))
        if d.fresh_notes:
            st.markdown(d.fresh_notes)
        key = get_secrets().get("anthropic")
        if st.button("⚖️ Check now", key=f"fresh-{d.id}", disabled=not key):
            assert key
            with st.spinner("Claude is checking current legislation…"):
                status, notes, cost = freshness.check_draft(get_config(), key, d)
            freshness.save_result(engine(), d.id, status, notes, cost)
            st.rerun()


def _html_with_schema(d: Draft) -> str:
    cfg = get_config()
    items = json_ld(
        title=d.meta_title or d.title, description=d.meta_description, markdown_text=d.markdown,
        language=d.language, site_url=cfg.site.url, about=cfg.writer.company_about,
        author=cfg.writer.author, published=d.created_at,
    )  # fmt: skip
    return (
        f"<!-- Meta title: {d.meta_title} -->\n<!-- Meta description: {d.meta_description} -->\n"
        + to_html(d.markdown, drop_h1=False)
        + "\n\n<!-- Schema markup (paste into the page's HTML) -->\n"
        + json_ld_script(items)
        + "\n"
    )


def _published_box(d: Draft) -> None:
    """Page address and date of the published article, and its Search Console numbers."""
    from datetime import date

    from sqlmodel import Session

    c1, c2, c3 = st.columns([4, 2, 1])
    url = c1.text_input("Page address on the site", d.published_url or d.update_of,
                        key=f"pub-url-{d.id}", placeholder="https://moyepravo.com.ua/…")  # fmt: skip
    when = c2.date_input("Published on", d.published_at or date.today(), key=f"pub-at-{d.id}")
    if c3.button("💾", key=f"pub-save-{d.id}", help="Save the address and date"):
        with Session(engine()) as s:
            row = s.get(Draft, d.id)
            if row is not None:
                row.published_url, row.published_at = url.strip(), when
                s.add(row)
                s.commit()
        st.toast("Saved: the article is tracked on the Search Console page")
        st.rerun()
    cfg = get_config()
    key_file = get_secrets().gsc_credentials_file or ""
    if not (d.published_url and d.published_at and key_file and cfg.site.gsc_property):
        return
    if st.button("📶 Search Console numbers", key=f"gsc-{d.id}"):
        from contentfetch.core.gsc import Gsc, GscError, performance_since

        try:
            g = Gsc(key_file, cfg.site.gsc_property)
            t = performance_since(g, d.published_url, d.published_at)
            qs = g.page_queries(d.published_url, limit=15)
        except GscError as e:
            st.error(str(e))
            return
        st.markdown(f"Since {d.published_at:%d.%m.%Y}: **{t.clicks}** clicks · "
                    f"**{t.impressions}** impressions · average position **{t.position or '—'}**")  # fmt: skip
        if qs:
            st.dataframe(pd.DataFrame(qs), hide_index=True, width="stretch")


def render_draft(d: Draft, search: Search, show_search: bool = False) -> None:
    """One draft: meta, checks, originality, preview/edit, actions, downloads."""
    cfg = get_config()
    assert d.id is not None
    o = d.originality or {}
    label = (
        f"#{d.id} · {DRAFT_STATUS.get(d.status, d.status)} · {d.title or d.keyword} · {d.language} · "
        f"{d.created_at.astimezone():%Y-%m-%d %H:%M} · "
        f"{VERDICT.get(str(o.get('verdict')), '?').split(':')[0]}"
        + (f" · version of #{d.revision_of}" if d.revision_of else "")
    )
    if show_search:
        label += f" · search: {search.primary_keyword}"
    with st.expander(label, expanded=bool(st.session_state.get(f"rewrite-open-{d.id}"))):
        c1, c2 = st.columns([3, 1])
        c1.caption(
            f"{d.template} · {MODELS.get(d.model, (d.model,))[0]} · "
            f"{o.get('words', 0)} words · cost ${d.cost_usd:.2f} · {len(d.source_ids)} sources"
            f" · {d.searches} web searches"
        )
        status = c2.selectbox("Status", list(DRAFT_STATUS), index=list(DRAFT_STATUS).index(d.status)
                              if d.status in DRAFT_STATUS else 0, format_func=lambda x: DRAFT_STATUS.get(x, x),
                              key=f"status-{d.id}", label_visibility="collapsed")  # fmt: skip
        if status != d.status:
            from sqlmodel import Session

            from contentfetch.core.plan import set_status as plan_status

            with Session(engine()) as s:
                row = s.get(Draft, d.id)
                if row is not None:
                    row.status = status
                    s.add(row)
                    s.commit()
            if d.plan_item_id and status in ("reviewed", "published"):
                plan_status(engine(), d.plan_item_id, status)
            st.rerun()
        if status == "published" or d.published_url:
            _published_box(d)
        if d.search_queries or d.found_pages:
            with st.popover("🔎 Research: searches and pages used"):
                if d.search_queries:
                    st.markdown("**Searches:**  \n" + "  \n".join(d.search_queries))
                for page in d.found_pages:
                    st.markdown(f"- [{page.get('title') or page.get('url')}]({page.get('url')})")
        if d.meta_title or d.meta_description:
            st.markdown(
                f"**Meta title** ({len(d.meta_title)} chars): {d.meta_title}  \n"
                f"**Meta description** ({len(d.meta_description)} chars): {d.meta_description}"
            )
        _seo_panel(d)
        with st.expander(
            f"🔁 Originality: {VERDICT.get(str(o.get('verdict')), 'not checked').split(':')[0]} · "
            f"max overlap {o.get('max_percent', 0)}% (limit {cfg.writer.max_overlap_percent:g}%)"
        ):
            per = o.get("per_source") or []
            if per:
                st.dataframe(pd.DataFrame(per)[["n", "percent", "title", "url"]],
                             hide_index=True, width="stretch")  # fmt: skip
            for p in o.get("passages") or []:
                st.markdown(f"> {p}")
        _freshness_panel(d)
        view, edit, ru = st.tabs(["Preview", "Edit", "🇷🇺 Russian version"])
        with view:
            st.markdown(d.markdown)
        with edit:
            new_md = st.text_area("Markdown", d.markdown, height=500, key=f"draft-md-{d.id}",
                                  label_visibility="collapsed")  # fmt: skip
            if st.button("💾 Save edits and re-check", key=f"draft-save-{d.id}"):
                d.markdown = new_md
                save_draft(engine(), cfg, search, d, article_sources(engine(), d.source_ids))
                st.toast("Saved and re-checked")
                st.rerun()
        with ru:
            if d.language == "ru":
                st.write("This draft is already in Russian.")
            else:
                _russian_box(d, search)
        open_key = f"rewrite-open-{d.id}"
        c1, c2, c3, c4, c5, c6 = st.columns([1, 1, 1.3, 2, 1.4, 1.4])
        md_path = Path(d.path) if d.path else None
        if md_path and md_path.exists():
            c1.download_button("⬇️ .md", md_path.read_bytes(), file_name=md_path.name,
                               mime="text/markdown", key=f"dl-md-{d.id}", on_click="ignore")  # fmt: skip
            docx = md_path.with_suffix(".docx")
            if docx.exists():
                c2.download_button(
                    "⬇️ .docx", docx.read_bytes(), file_name=docx.name,
                    key=f"dl-docx-{d.id}", on_click="ignore",
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )  # fmt: skip
        c3.download_button(
            "⬇️ HTML + schema", _html_with_schema(d),
            file_name=(md_path.stem if md_path else f"draft-{d.id}") + ".html", mime="text/html",
            key=f"dl-html-{d.id}", on_click="ignore",
            help="Article HTML plus schema markup (Article, FAQPage, LegalService) to paste "
            "into your site.",
        )  # fmt: skip
        if c4.button(
            "✖ Close corrections" if st.session_state.get(open_key) else "✍️ Rewrite with corrections",
            key=f"rewrite-toggle-{d.id}", type="primary",
            help="Write what to change; Claude rewrites the text and saves it as a new version.",
        ):  # fmt: skip
            st.session_state[open_key] = not st.session_state.get(open_key, False)
            st.rerun()
        if md_path and md_path.exists() and c5.button("📂 Finder", key=f"finder-{d.id}"):
            open_in_finder(md_path, reveal=True)
        if c6.button("Remove", key=f"rm-draft-{d.id}",
                     help="Removes it from the app; the files stay on disk."):  # fmt: skip
            delete_draft(engine(), d.id)
            st.rerun()
        if st.session_state.get(open_key):
            st.markdown("#### ✍️ Your corrections")
            rewrite_box(d, search)
