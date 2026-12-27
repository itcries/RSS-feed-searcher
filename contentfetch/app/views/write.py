"""Write Article: a content brief from chosen articles, then a new article written by Claude."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pandas as pd
import streamlit as st
from sqlmodel import Session, col, select

from contentfetch.app.drafts_ui import VERDICT, key_table, render_draft
from contentfetch.app.state import engine
from contentfetch.app.ui import pick_search
from contentfetch.config import MAX_MIN_WORDS, get_config, get_secrets
from contentfetch.core.gsc import Gsc, GscError, prompt_queries, ranking_page, site_queries
from contentfetch.core.keywords import saved_keywords
from contentfetch.core.sites import existing_articles, page_kind, site_pages, sync_site
from contentfetch.core.write.answers import focus_brief
from contentfetch.core.write.brief import build_brief, render_brief, top_length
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
    split_key_report,
)
from contentfetch.core.write.prompts import (
    Company,
    PromptOptions,
    build_chat_prompt,
    build_system_prompt,
    build_user_message,
    missing_keys,
    parse_keys,
)
from contentfetch.core.write.service import (
    cases_for,
    internal_links,
    off_country,
    other_topics,
    pick_sources,
    read_our_page,
)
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
    st.info("No finished searches yet. Run one on the **Find Sources** page first.")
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
# Pages about Russia and encyclopaedias never become material (older searches still have them).
dropped = [(a, why) for a in arts if (why := off_country(a))]
arts = [a for a in arts if a.id not in {d.id for d, _ in dropped}]
drafts = list_drafts(engine(), sid)

tab_new, tab_drafts = st.tabs(["New article", f"Drafts ({len(drafts)})"])


# --------------------------------------------------------------------------- new article
def _gsc_help(
    cfg: Any,
    rows: list[dict[str, Any]],
    found: list[dict[str, Any]],
    ranking: dict[str, Any] | None,
    keyword: str,
) -> None:
    """How Search Console feeds this article's prompt, with what it found for this topic."""
    connected = bool(get_secrets().gsc_credentials_file and cfg.site.gsc_property)
    if not connected:
        status = "❌ не підключено — підключіть у Settings → Search Console"
    elif not rows:
        status = "⚠️ підключено, але даних за 90 днів немає (або помилка читання)"
    else:
        status = (
            f"✅ {cfg.site.gsc_property} · {len(rows)} пар «запит → сторінка» за 90 днів · "
            f"на тему «{keyword}»: {len(found)} запитів"
            + (f", наша сторінка вже в Google: {ranking['page']}" if ranking else "")
        )
    with st.expander("ℹ️ Як Search Console використовується в промпті"):
        st.markdown(
            f"**Стан:** {status}\n\n"
            "**1. Запити, за якими Google уже показує наш сайт.** Застосунок бере з Search "
            "Console запити за 90 днів і відбирає ті, що стосуються теми (для однослівної теми — "
            "з цим словом, для довшої — щонайменше 2/3 слів). Запити сторінок міст "
            "відкидаються, якщо тема не про місто. Нижче вони в списку «🔎 Search Console»: "
            "позначено 8 найпопулярніших, можна зняти чи додати. Позначені йдуть у промпт "
            "розділом «Як нас уже шукають у Google» (запит · покази · позиція), і Claude дає "
            "на кожен пряму відповідь у H2/H3, першому реченні розділу або FAQ. Запити, що "
            "збігаються з головним чи додатковими ключами, не дублюються.\n\n"
            "**2. Наша сторінка вже ранжується за ключем.** Якщо якась наша сторінка має від 20 "
            "показів за цим ключем, зверху з'явиться попередження, а в режимі «🔄 Update our "
            "existing article» вона буде першою в списку. Краще оновити її, ніж писати нову "
            "статтю, яка конкуруватиме з нею в Google.\n\n"
            "**3. Оновлення статті.** Коли обрано сторінку для оновлення, її запити з Search "
            "Console (від 10 показів, до 10 запитів) додаються в SEO-ключі, щоб оновлена стаття "
            "не втратила позиції, які вже має.\n\n"
            "**Не потрапляє в промпт:** кліки, CTR і загальна статистика — вони на сторінці "
            "Search Console. Дані кешуються на 1 годину. Підбір іде за полем «Main keyword» "
            f"(зараз «{keyword}»): після зміни ключа список запитів оновлюється сам; щоб він "
            "потрапив у промпт, натисніть «✅ Create the prompt»."
        )


@st.cache_data(ttl=3600, show_spinner="Reading Search Console…")
def _gsc_rows(key_file: str, prop: str) -> list[dict[str, Any]]:
    """Our query × page data for 90 days (once an hour); [] when not connected or on error."""
    if not key_file or not prop:
        return []
    try:
        return site_queries(Gsc(key_file, prop))
    except GscError as e:
        st.caption(f"Search Console: {e}")
        return []


def _new_article(search: Search, sid: int) -> None:
    if not arts:
        st.write("This search has no extracted articles.")
        return

    st.subheader("1. Sources")
    if dropped:
        st.caption("🚫 Not used (only pages about Ukraine that answer the query): "
                   + "; ".join(f"{a.title} — {why}" for a, why in dropped))  # fmt: skip
    if search.min_words > MAX_MIN_WORDS:
        st.warning(
            f"This search skipped every page shorter than {search.min_words} words, so most "
            "Ukrainian pages on the topic are missing. Run it again on **Find Sources**: the "
            f"limit is now at most {MAX_MIN_WORDS} words."
        )
    ticked = set(pick_sources(arts, search.language, min(8, cfg.writer.max_sources)))
    df = pd.DataFrame(
        [
            {
                "use": a.id in ticked,
                "rank": a.rank,
                "score": round(a.score, 1),
                "title": a.title,
                "site": a.site_name or a.domain,
                "lang": a.language,
                "words": a.word_count,
                "id": a.id,
            }
            for a in arts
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
    st.caption(
        f"{len(chosen_ids)} sources selected. Claude does not get their texts, only the short "
        "passages that answer your keyword and SEO keys; the more good pages, the better the "
        f"choice. Questions and subtopics come from all {len(arts)} pages the search found."
    )

    sources = article_sources(engine(), chosen_ids)
    _combine_box(search, sid, chosen_ids)

    st.subheader("2. Article settings")
    st.caption(
        "Fill in the fields and press **✅ Create the prompt**. The prompt is built only from "
        "what is in this form at that moment; edit a field later and press the button again."
    )
    wr = cfg.writer
    lang_codes = list(cfg.languages)
    templates = wr.templates
    tpl_names = [t.name for t in templates] + ["(no template)"]
    default_kw = (search.keyword_variants or {}).get(search.language) or search.primary_keyword
    top_words, top_pages = top_length([a.word_count for a in arts])
    default_words = max(600, min(3000, round((top_words or 1200) / 100) * 100))
    suggested = [
        q
        for q in dict.fromkeys(
            # Not the keyword's versions in other languages: they are not keys of this text.
            [*parse_keys("\n".join(search.secondary_keywords)), *(search.custom_queries or [])]
        )
        if q.strip() and q.strip().lower() != default_kw.strip().lower()
        and not re.match(r"^(uk|ru|en):", q.strip()) and "site:" not in q
    ]  # fmt: skip
    # The two key fields live outside the form and keep their own state: typed text is never
    # replaced by the page, only added to. "-keep" survives a visit to another page (Streamlit
    # drops the state of widgets that are not shown), search.write_keys survives a reload.
    kw_key, seo_key = f"write-kw-{sid}", f"write-seo-{sid}"
    stored = search.write_keys or {}
    if kw_key not in st.session_state:
        st.session_state[kw_key] = st.session_state.get(
            f"{kw_key}-keep", stored.get("keyword") or default_kw
        )
    if seo_key not in st.session_state:
        st.session_state[seo_key] = st.session_state.get(
            f"{seo_key}-keep", stored.get("seo", "\n".join(suggested))
        )

    def _add_keys(new: list[str]) -> None:
        st.session_state[seo_key] = "\n".join(
            parse_keys("\n".join([st.session_state.get(seo_key, ""), *new]))
        )

    # One query = one article: warn when our site or our drafts already cover this keyword.
    our_pages = site_pages(engine(), own=True)
    same = existing_articles(default_kw, our_pages)
    with Session(engine()) as s:
        same_drafts = [
            d for d in s.exec(select(Draft).where(col(Draft.search_id) != sid)).all()
            if d.keyword.strip().lower() == default_kw.strip().lower()
        ]  # fmt: skip
    if same:
        st.warning(
            f"Our site already has an article on «{default_kw}»: "
            + ", ".join(f"[{m.title}]({m.url})" for m in same)
            + ". A second article on the same query would compete with it in Google: better "
            "choose **🔄 Update our article** below."
        )
    if same_drafts:
        st.info(
            f"There are already drafts for «{default_kw}» in other searches: "
            + ", ".join(f"#{d.id} ({d.status})" for d in same_drafts[:5])
            + " (Drafts page)."
        )
    # Search Console: what Google already shows us for this topic.
    gsc_rows = _gsc_rows(get_secrets().gsc_credentials_file or "", cfg.site.gsc_property)
    ranking = None
    gsc_found: list[dict[str, Any]] = []
    # Follows the «Main keyword» field (updated as soon as it is edited), else the search's.
    gsc_kw = (st.session_state.get(f"write-kw-{sid}") or default_kw).strip() or default_kw
    if gsc_rows:
        ranking = ranking_page(gsc_kw, gsc_rows, skip=(cfg.site.url,))
        gsc_found = prompt_queries(gsc_kw, gsc_rows, limit=15)
    _gsc_help(cfg, gsc_rows, gsc_found, ranking, gsc_kw)
    if ranking and ranking["page"].rstrip("/") not in {m.url.rstrip("/") for m in same}:
        st.info(
            f"Google already shows our page [{ranking['page']}]({ranking['page']}) for this topic: "
            f"{ranking['impressions']} impressions in 90 days, average position "
            f"{ranking['position']:g} (queries: {', '.join(ranking['queries'][:5])}). If it is "
            "about the same thing, **🔄 update it** rather than write a new article that would "
            "compete with it; if it is a service or city page, a new article linking to it is fine."
        )
    articles = sorted(
        (
            pg
            for pg in our_pages
            if page_kind(pg.url) == "page"
            and urlsplit(pg.url).path.strip("/") not in ("", "ru", "en", "uk")
        ),
        key=lambda pg: pg.url,
    )
    mode = st.radio(
        "What to write", ["new", "update"], horizontal=True, key=f"write-mode-kind-{sid}",
        index=1 if same else 0,
        format_func=lambda m: {"new": "✍️ New article",
                               "update": "🔄 Update our existing article"}[m],
    )  # fmt: skip
    update_url = ""
    if mode == "update":
        first = [m.url for m in same] + ([ranking["page"]] if ranking else [])
        urls = list(dict.fromkeys([*first, *(pg.url for pg in articles)]))
        titles = {pg.url: pg.h1 or pg.title for pg in our_pages}
        update_url = st.selectbox(
            "Our article to update", urls, key=f"write-update-url-{sid}",
            format_func=lambda u: f"{titles.get(u, '')} — {u}",
            accept_new_options=True,
            help="Pick a page from your sitemap or paste its URL. Claude gets its current text "
            "and updates it with the search results and current norms.",
        ) or ""  # fmt: skip
    if update_url and get_secrets().gsc_credentials_file and cfg.site.gsc_property:
        # Queries the page already shows for in Google: keep and strengthen them.
        ck = f"gsc-page-q-{update_url}"
        if ck not in st.session_state:
            try:
                st.session_state[ck] = Gsc(get_secrets().gsc_credentials_file or "",
                                           cfg.site.gsc_property).page_queries(update_url)  # fmt: skip
            except GscError as e:
                st.session_state[ck] = []
                st.caption(f"Search Console: {e}")
        page_q = [r for r in st.session_state[ck] if r["impressions"] >= 10][:10]
        if page_q:
            st.caption("Queries this page already gets in Google (90 days), added to the SEO "
                       "keys: " + ", ".join(f"{r['query']} ({r['position']})" for r in page_q))  # fmt: skip
            if st.session_state.get(f"{seo_key}-page") != update_url:  # once per page
                _add_keys([r["query"] for r in page_q])
                st.session_state[f"{seo_key}-page"] = update_url
    gsc_pick: list[str] = []
    gsc_by_q = {g["query"]: g for g in gsc_found}
    if gsc_found:
        gsc_pick = st.multiselect(
            "🔎 Search Console: queries we already show for, for the prompt",
            list(gsc_by_q), default=list(gsc_by_q)[:8], key=f"write-gsc-q-{sid}-{gsc_kw}",
            format_func=lambda q: f"{q} · {gsc_by_q[q]['impressions']} показів · "
            f"позиція {gsc_by_q[q]['position']:g}",
            help="Real phrasings people used to find our site (90 days). They go into the prompt "
            "as «Як нас уже шукають у Google»: Claude answers each where it fits. City-page "
            "queries are left out unless the keyword is about that city.",
        )  # fmt: skip
    elif gsc_rows:
        st.caption("Search Console: no queries on this topic yet (a new topic for the site).")
    saved = saved_keywords(engine(), default_kw)
    if saved:

        def _label(k: str) -> str:
            r = by_kw[k]
            kd = f" · складність {r['difficulty']:.0f}" if r["difficulty"] is not None else ""
            return f"{k} · популярність {r['popularity']:.0f}{kd}"

        by_kw = {r["keyword"]: r for r in saved}
        pick_key = f"write-saved-kw-{sid}"

        def _add_picked() -> None:
            _add_keys(st.session_state.get(pick_key, []))
            st.session_state[pick_key] = []

        st.multiselect(
            "➕ Add saved keywords from Keyword Research to the SEO keys",
            list(by_kw), key=pick_key, format_func=_label, on_change=_add_picked,
            max_selections=1,  # Enter presses «Select N matches»: without this it added all of them
            placeholder="Type to search; the closest to the main keyword are on top",
            help="Pick keywords one at a time: each goes straight to the SEO keys field below, "
            "where you can edit or delete it.",
        )  # fmt: skip
    keyword = st.text_input("Main keyword", key=kw_key).strip() or default_kw
    seo_txt = st.text_area(
        "SEO keys (one per line or comma-separated; the main keyword is added automatically)",
        key=seo_key, height=180,
        help="Exactly these keys go into the prompt as a numbered list; Claude uses every one "
        "1–3 times, spread over headings and text.",
    )  # fmt: skip
    st.session_state[f"{kw_key}-keep"], st.session_state[f"{seo_key}-keep"] = keyword, seo_txt
    seo_keys = [k for k in parse_keys(seo_txt) if k.casefold() != keyword.casefold()]
    st.caption(f"Keys for the prompt: 1 main + {len(seo_keys)} extra.")
    fit = max(5, int(st.session_state.get(f"write-words-{sid}", default_words)) // 100)
    if len(seo_keys) > fit:
        st.warning(
            f"{len(seo_keys)} extra keys are too many for this length: Claude will skip some or "
            f"the text will sound unnatural. Keep about {fit} (one per 100 words) or make the "
            "article longer."
        )
    with st.form(key=f"article-settings-{sid}"):
        c1, c2, c3 = st.columns([1, 2, 1])
        language = c1.selectbox(
            "Write in", lang_codes,
            index=lang_codes.index(search.language) if search.language in lang_codes else 0,
            format_func=lambda c: cfg.languages.get(c, c), key=f"write-lang-{sid}",
        )  # fmt: skip
        tpl_name = c2.selectbox("Article type (prompt template)", tpl_names,
                                key=f"write-tpl-{sid}",
                                help="Edit or add templates in Settings → Writing.")  # fmt: skip
        words = c3.number_input("Article length (words)", 300, 6000, default_words, step=100,
                                key=f"write-words-{sid}",
                                help=f"Suggested {default_words}: the average of the top "
                                f"{top_pages} pages this search found (≈{top_words} words; very "
                                "short pages and outliers are left out). Claude keeps within ±10% "
                                "and is told to stop earlier rather than pad the text.")  # fmt: skip
        with st.expander("🏢 Company, author and our cases (E-E-A-T)"):
            st.caption(
                "Defaults come from Settings → Writing; changes here apply to this article only."
            )
            about = st.text_area("About the company (for the call to action)", wr.company_about,
                                 key=f"write-about-{sid}")  # fmt: skip
            strengths = st.text_area("Our strengths (only true, checkable things)", wr.strengths,
                                     key=f"write-strengths-{sid}")  # fmt: skip
            author = st.text_input("Author / expert", wr.author, key=f"write-author-{sid}",
                                   placeholder="Адвокат …, … років практики")  # fmt: skip
            cases = st.text_area("Our cases (Claude uses only what is written here)", wr.cases,
                                 key=f"write-cases-{sid}", height=150)  # fmt: skip
            style_sample = st.text_area("Sample of our text, for the tone (optional)",
                                        wr.style_sample, key=f"write-style-{sid}")  # fmt: skip
        notes = st.text_area("Your notes for Claude (optional)", key=f"write-notes-{sid}",
                             placeholder="напр.: тон дружній, звертайся на «ви»; додай чекліст документів")  # fmt: skip
        angle = st.text_area(
            "Your angle and own material (optional, makes the article more unique)",
            key=f"write-angle-{sid}",
            help="Your viewpoint, experience, data. Claude builds the article around it and "
            "does not invent details beyond it.",
        )  # fmt: skip
        c1, c2 = st.columns([3, 1])
        research = c1.checkbox(
            "🔎 Research the topic on the web while writing", value=wr.research,
            key=f"write-research-{sid}",
            help="API: Claude searches the web. Claude chat: turn on web search in the chat.",
        )  # fmt: skip
        max_searches = c2.number_input("Max searches", 1, 20, wr.max_searches,
                                       key=f"write-maxs-{sid}")  # fmt: skip
        c1, c2 = st.columns([3, 1])
        add_sources = c1.checkbox("Add a list of sources at the end", value=False,
                                  key=f"write-addsrc-{sid}")  # fmt: skip
        answer_words = c2.number_input(
            "Words of answers", 100, 3000, wr.answer_words, step=100, key=f"write-answers-{sid}",
            help="All sources together: only the passages that answer the query go into the "
            "prompt, up to this many words.",
        )  # fmt: skip
        # A flag, not the button's value: leaving the keys field also reruns the page, and that
        # rerun would interrupt the creation and lose the click.
        create_key = f"write-create-{sid}"
        st.form_submit_button(
            "✅ Create the prompt", type="primary",
            on_click=lambda: st.session_state.update({create_key: True}),
        )  # fmt: skip
    created = st.session_state.get(create_key, False)

    key = f"prompt-{sid}"
    if created:
        if cfg.site.url:
            with st.spinner("Reading your sitemap for internal links…"):
                try:
                    added, removed, total = asyncio.run(sync_site(engine(), cfg, cfg.site.url))
                    note = f"Sitemap read: {total} pages"
                    note += f", {added} new" if added else ""
                    note += f", {removed} removed" if removed else ""
                except Exception as e:  # the prompt still works with the last index
                    note = f"Sitemap not read ({type(e).__name__}); using the last index."
                st.session_state[f"sitemap-{sid}"] = note
        our_text = ""
        if update_url:
            with st.spinner("Reading our article…"):
                try:
                    _, our_text = asyncio.run(read_our_page(cfg, update_url))
                except Exception:
                    our_text = ""
            if not our_text:
                st.session_state[create_key] = False
                st.error(f"Couldn't read {update_url}. Check the address and try again.")
                return
        # Full texts: only the chosen pages; the analysis (outline, gaps, questions): every page
        # the search found. Chosen pages keep their number from the search results.
        serp = article_sources(engine(), [a.id for a in arts if a.id is not None])
        by_url = {x.url: x for x in serp}
        brief = build_brief(
            keyword or search.primary_keyword, [by_url.get(x.url, x) for x in sources], serp=serp
        )
        with st.spinner("Looking for the answers in the sources…"):
            focus_brief(brief, [*seo_keys, *gsc_pick], int(answer_words), cfg.rank)
        topic_text = (
            f"{keyword} {' '.join(seo_keys)} "
            + " ".join(i.heading for i in brief.outline[:10])
            + " "
            + " ".join(brief.lsi_phrases)
        )
        links = internal_links(engine(), cfg, topic_text)
        neighbours = other_topics(engine(), keyword, topic_text)
        with Session(engine()) as s:
            row = s.get(Search, sid)
            if row is not None:
                row.write_keys = {"keyword": keyword, "seo": seo_txt}
                s.add(row)
                s.commit()
        template = next((t.instructions for t in templates if t.name == tpl_name), "")
        system = build_system_prompt(
            PromptOptions(
                language=language, keyword=keyword, template=template, words=int(words),
                add_sources=add_sources, notes=notes, angle=angle, research=research,
                max_searches=int(max_searches), seo_keys=seo_keys, lsi=brief.lsi_phrases,
                internal_links=links, other_topics=neighbours,
                site_url=cfg.site.url, update_url=update_url,
                gsc_queries=[(q, gsc_by_q[q]["impressions"], gsc_by_q[q]["position"])
                             for q in gsc_pick],
                company=Company(about=about, strengths=strengths, author=author,
                                cases=cases_for(cases, keyword, seo_keys),
                                style_sample=style_sample),
                meta=wr.meta, faq=wr.faq, examples=wr.examples, ai_search=wr.ai_search,
                images=wr.images, image_style=wr.image_style, top_length=(top_words, top_pages),
            )
        )  # fmt: skip
        st.session_state[key] = {
            "chosen_ids": list(chosen_ids), "sources": sources, "brief": brief, "links": links,
            "system": system, "user": build_user_message(brief, our_text, update_url),
            "neighbours": neighbours, "update_url": update_url,
            "language": language, "tpl_name": tpl_name, "keyword": keyword, "words": int(words),
            "gsc_queries": gsc_pick, "seo_keys": seo_keys, "notes": notes, "angle": angle, "research": research,
            "max_searches": int(max_searches), "cases": bool(cases.strip()),
            "author": bool(author.strip()), "answer_words": sum(len(f.text.split()) for f in brief.answers),
            "at": __import__("datetime").datetime.now().strftime("%H:%M:%S"),
        }  # fmt: skip
        st.session_state[create_key] = False

    p = st.session_state.get(key)
    if not p:
        st.info("Fill in the fields above and press **✅ Create the prompt**.")
        return
    if p["chosen_ids"] != list(chosen_ids):
        st.warning("The selected sources changed after the prompt was created. Press "
                   "**✅ Create the prompt** again.")  # fmt: skip
        return
    brief_now = p["brief"]
    if p["answer_words"] < 200:
        st.warning(
            "The sources have few direct answers to these keys. Tick more pages, run a new "
            "search, or let Claude search the web (it is told to look for the missing answers)."
        )
    st.success(
        f"Prompt created at {p['at']} · {cfg.languages.get(p['language'], p['language'])} · "
        f"{p['tpl_name']} · ≈{p['words']} words · keyword «{p['keyword']}» · "
        f"{len(p['seo_keys'])} SEO keys · {len(brief_now.answers)} answers from {len({f.n for f in brief_now.answers})} "
        f"pages ({p['answer_words']} words) · "
        f"cases: {'yes' if p['cases'] else 'no'} · author: {'yes' if p['author'] else 'no'} · "
        f"notes: {'yes' if p['notes'].strip() else 'no'} · angle: {'yes' if p['angle'].strip() else 'no'} · "
        f"research: {'yes' if p['research'] else 'no'}"
    )
    if (keyword, seo_keys) != (p["keyword"], p["seo_keys"]):
        st.warning("You changed the keys after this prompt was created: it still has the old "
                   "ones. Press **✅ Create the prompt** again.")  # fmt: skip
    brief, links, sources = p["brief"], p["links"], p["sources"]
    system, user = p["system"], p["user"]
    language, tpl_name, keyword, words = p["language"], p["tpl_name"], p["keyword"], p["words"]
    seo_keys, notes, angle = p["seo_keys"], p["notes"], p["angle"]
    research, max_searches = p["research"], p["max_searches"]

    with st.expander("📋 Brief: questions and answers found in the sources (part of the prompt)"):
        brief_md = render_brief(brief)
        st.markdown(brief_md)
        st.download_button("Download brief (.md)", brief_md, file_name="brief.md",
                           mime="text/markdown", on_click="ignore")  # fmt: skip
    if p.get("gsc_queries"):
        st.caption("🔎 Search Console queries in the prompt: " + ", ".join(p["gsc_queries"]))
    lost = missing_keys(system, keyword, seo_keys)
    if lost:
        st.error("These keys did not get into the prompt: " + "; ".join(lost))
    if seo_keys:
        with st.expander(f"🔑 Checked: all {len(seo_keys) + 1} keys are in the prompt"
                         if not lost else "🔑 Keys", expanded=bool(lost)):  # fmt: skip
            st.markdown(f"- **{keyword}** (main)\n" + "\n".join(f"- {k}" for k in seo_keys))
    if st.session_state.get(f"sitemap-{sid}"):
        st.caption("🗺 " + st.session_state[f"sitemap-{sid}"])
    if links or p.get("neighbours"):
        with st.expander(f"🔗 Internal links ({len(links)} of our pages) and neighbouring topics"):
            st.markdown("**Picked for this topic**")
            for title, url in links:
                st.markdown(f"- {title} — {url}")
            if p.get("neighbours"):
                st.markdown("**Planned separate articles** (covered briefly, not in depth):  \n"
                            + "  \n".join(p["neighbours"]))  # fmt: skip

    st.subheader("3. Write")
    mode = st.radio(
        "How to write", ["chat", "api"], horizontal=True, key=f"write-mode-{sid}",
        format_func=lambda m: {"chat": "📋 Copy the prompt to Claude chat (uses your Claude plan)",
                               "api": "🤖 Claude API (automatic, paid per use)"}[m],
    )  # fmt: skip
    if mode == "chat":
        _chat_mode(search, sid, brief, system, user, keyword, language, tpl_name, notes, angle,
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
        f"estimated cost ≈ {price}. Cheaper: fewer words of answers, research "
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
                update_of=p.get("update_url", ""), published_url=p.get("update_url", ""),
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


def _chat_mode(search: Search, sid: int, brief: Any, system: str, user: str, keyword: str,
               language: str,
               tpl_name: str, notes: str, angle: str, chosen_ids: list[int], seo_keys: list[str],
               sources: Any) -> None:  # fmt: skip
    """Prompt to copy into claude.ai, then paste the answer back to save it as a draft."""
    cfg = get_config()
    prompt = build_chat_prompt(system, user)
    c1 = st.container()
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
        text, key_report = split_key_report(text)
        upd = (st.session_state.get(f"prompt-{sid}") or {}).get("update_url", "")
        draft = save_draft(
            engine(), cfg, search,
            Draft(search_id=sid, keyword=keyword, language=language, template=tpl_name,
                  notes=notes, angle=angle, model="claude.ai (chat)", source_ids=chosen_ids,
                  markdown=text, cost_usd=0.0, seo_keys=seo_keys, lsi=brief.lsi_phrases,
                  update_of=upd, published_url=upd),
            sources,
        )  # fmt: skip
        o = draft.originality
        st.success(
            f"Saved as {Path(draft.path or '').name} · "
            f"{VERDICT.get(str(o.get('verdict')), '')} (max overlap {o.get('max_percent')}%). "
            "Open the **Drafts** tab for the SEO checklist, edits and downloads."
        )
        with st.expander("🔑 Keys in the text, counted by the app", expanded=True):
            key_table(draft.markdown, [keyword, *seo_keys])
        if key_report:
            with st.expander(
                "🔑 Промпти для зображень і звіт по ключах (не зберігаються в чернетці)",
                expanded=True,
            ):
                st.markdown(key_report)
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
