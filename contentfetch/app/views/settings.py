"""Settings: edits config.yaml; API keys go to .env only (never DB or logs)."""

from __future__ import annotations

import re
from pathlib import Path
from secrets import token_urlsafe as secrets_token
from typing import Any

import pandas as pd
import streamlit as st
from pydantic import ValidationError
from sqlalchemy import text

from contentfetch.app.state import engine
from contentfetch.app.ui import searxng_ok
from contentfetch.config import (
    ALL_FORMATS,
    ENV_PATH,
    FORMAT_LABELS,
    MAX_MIN_WORDS,
    PromptTemplate,
    config_path,
    get_config,
    get_secrets,
    load_config,
    save_config,
    write_env_key,
)
from contentfetch.core.extract.pdf import pdf_available
from contentfetch.core.fetch.browser import playwright_available
from contentfetch.core.gsc import (
    Gsc,
    GscError,
    finish_sign_in,
    read_client,
    service_email,
    sign_in_url,
)
from contentfetch.core.rank.embeddings import embeddings_installed
from contentfetch.core.urls import parse_domain_list
from contentfetch.core.write.claude import MODELS

st.title("⚙️ Settings")
st.caption(f"Saved to `{config_path()}`. API keys are saved only to `{ENV_PATH}`.")

cfg = load_config()  # fresh copy to edit
secrets = get_secrets()


def _redirect_uri() -> str:
    """This Settings page's address, as Google must send the user back to it."""
    h = st.context.headers
    host = h.get("X-Forwarded-Host") or h.get("Host") or "localhost:8501"
    proto = h.get("X-Forwarded-Proto") or (
        "http" if host.startswith(("localhost", "127.")) else "https"
    )
    return f"{proto}://{host}/settings"


# Coming back from Google's sign-in page: ?code=…&state=…
_qp = st.query_params
if "code" in _qp and "state" in _qp:
    _state_file = cfg.db_path.parent / "gsc-oauth-state"
    _expected = _state_file.read_text() if _state_file.exists() else ""
    _code, _st = _qp["code"], _qp["state"]
    st.query_params.clear()
    if not _expected or _st != _expected or not secrets.gsc_oauth_client_file:
        st.error("This sign-in link is outdated. Press 🔐 Sign in with Google again.")
    else:
        _state_file.unlink(missing_ok=True)
        try:
            _dest = cfg.db_path.parent / "gsc-token.json"
            finish_sign_in(
                read_client(secrets.gsc_oauth_client_file), _code, _redirect_uri(), _dest
            )
        except GscError as e:
            st.error(str(e))
        else:
            write_env_key("gsc_credentials_file", str(_dest))
            secrets = get_secrets()
            try:
                st.session_state["gsc-sites"] = Gsc(str(_dest), "-").sites()
            except GscError:
                pass
            st.success("Signed in to Search Console. Open **Website & competitors**, pick your "
                       "property and press **💾 Save settings**.")  # fmt: skip
elif "error" in _qp:
    st.error(f"Google sign-in was cancelled ({_qp['error']}).")
    st.query_params.clear()

tabs = st.tabs(
    [
        "Search",
        "API keys",
        "Defaults & output",
        "Fetching",
        "Ranking & domains",
        "Languages",
        "Writing (Claude)",
        "Website & competitors",
        "Maintenance",
    ]
)

# --------------------------------------------------------------------------- search
with tabs[0]:
    providers: list[Any] = ["searxng", "brave", "tavily", "serpapi"]
    cfg.search.provider = st.selectbox(
        "Default search provider",
        providers,
        index=providers.index(cfg.search.provider),
        format_func=lambda p: p + ("" if p == "searxng" or secrets.get(p) else " (needs API key)"),
    )
    cfg.search.searxng_url = st.text_input("SearXNG URL", cfg.search.searxng_url)
    st.write(
        "SearXNG status:",
        "🟢 answering" if searxng_ok(cfg.search.searxng_url) else "🔴 not reachable",
    )
    c1, c2, c3, c4 = st.columns(4)
    cfg.search.results_per_query = c1.number_input(
        "Results per page", 1, 100, cfg.search.results_per_query
    )
    cfg.search.max_pages_per_query = c2.number_input(
        "Pages per query", 1, 10, cfg.search.max_pages_per_query
    )
    cfg.search.max_queries = c3.number_input("Max query variants", 1, 30, cfg.search.max_queries)
    cfg.search.candidate_multiplier = c4.number_input(
        "Fetch up to N× articles", 1, 20, cfg.search.candidate_multiplier,
        help="With 20 articles to save and 4×, up to 80 pages are fetched.",
    )  # fmt: skip
    na = st.text_area(
        "Never treat as articles (video/social sites)", "\n".join(cfg.search.non_article_domains)
    )
    cfg.search.non_article_domains = parse_domain_list(na)
    ua = st.text_area(
        "Ukrainian sites outside .ua (count as Ukrainian for the filter and the bonus)",
        "\n".join(cfg.search.ukrainian_domains), height=150,
    )  # fmt: skip
    cfg.search.ukrainian_domains = parse_domain_list(ua)
    tlds = st.text_input(
        "Blocked top-level domains (space-separated)", " ".join(cfg.search.blocked_tlds)
    )
    cfg.search.blocked_tlds = [t.strip(". ").lower() for t in tlds.split() if t.strip(". ")]

# --------------------------------------------------------------------------- api keys
with tabs[1]:
    st.write("Optional. Each provider becomes selectable once its key is set. Keys are written to "
             "`.env` (readable only by you) and are never shown again, stored in the database, or logged.")  # fmt: skip
    for provider, label, url in (
        ("brave", "Brave Search API", "https://brave.com/search/api/"),
        ("tavily", "Tavily", "https://tavily.com/"),
        ("serpapi", "SerpAPI", "https://serpapi.com/"),
    ):
        has = bool(secrets.get(provider))
        c1, c2, c3 = st.columns([3, 1, 1])
        new = c1.text_input(
            f"{label} key {'(set ✓)' if has else '(not set)'}",
            type="password",
            key=f"key-{provider}",
            placeholder="paste a new key to replace" if has else "paste key",
            help=url,
        )
        if c2.button("Save key", key=f"save-{provider}", disabled=not new.strip()):
            write_env_key(f"{provider}_api_key", new.strip())
            st.toast(f"{label} key saved to .env")
            st.rerun()
        if has and c3.button("Remove", key=f"rm-{provider}"):
            write_env_key(f"{provider}_api_key", "")
            st.rerun()

# --------------------------------------------------------------------------- defaults & output
with tabs[2]:
    d = cfg.defaults
    c1, c2, c3 = st.columns(3)
    langs = list(cfg.languages)
    d.languages = c1.multiselect(
        "Default article languages (first = preferred)", langs,
        default=[x for x in d.languages if x in langs] or langs[:1],
    ) or langs[:1]  # fmt: skip
    d.language = d.languages[0]
    d.region = c2.text_input("Default region", d.region, max_chars=2).upper()
    d.ukrainian_sites_only = st.checkbox("Ukrainian sites only by default", d.ukrainian_sites_only)
    d.date_filter = c3.selectbox("Default date filter", ["any", "year", "month", "week"],
                                 index=["any", "year", "month", "week"].index(d.date_filter))  # fmt: skip
    c1, c2 = st.columns(2)
    d.max_articles = c1.number_input("Default articles to save", 1, 500, d.max_articles)
    d.min_words = c2.number_input(
        "Skip pages shorter than (words)",
        0,
        MAX_MIN_WORDS,
        min(d.min_words, MAX_MIN_WORDS),
        step=50,
    )
    fmt_options: list[Any] = list(ALL_FORMATS)
    d.formats = st.multiselect("Default formats", fmt_options, default=list(d.formats),
                               format_func=lambda f: FORMAT_LABELS[f])  # fmt: skip
    d.output_dir = st.text_input("Output folder", d.output_dir)
    d.auto_save = st.checkbox("Auto-save top results by default", d.auto_save)
    st.markdown("**Files**")
    c1, c2 = st.columns(2)
    cfg.save.on_conflict = c1.radio(
        "If a file already exists", ["suffix", "skip"], index=["suffix", "skip"].index(cfg.save.on_conflict),
        format_func=lambda x: {"suffix": "Keep both (add -2, -3…)", "skip": "Skip the new file"}[x],
    )  # fmt: skip
    cfg.save.max_filename_length = c2.number_input(
        "Max file name length", 20, 200, cfg.save.max_filename_length
    )
    cfg.save.transliterate_filenames = st.checkbox(
        "Transliterate Cyrillic file names to Latin (як-зробити → yak-zrobyty); off keeps Cyrillic",
        cfg.save.transliterate_filenames,
    )
    cfg.save.download_images = st.checkbox(
        "Download article images next to the files (otherwise image links point to the web)",
        cfg.save.download_images,
    )

# --------------------------------------------------------------------------- fetching
with tabs[3]:
    f = cfg.fetch
    c1, c2, c3 = st.columns(3)
    f.concurrency = c1.number_input("Parallel downloads", 1, 64, f.concurrency)
    f.per_domain_delay_seconds = c2.number_input("Seconds between requests to one site", 0.0, 30.0,
                                                 float(f.per_domain_delay_seconds), step=0.5)  # fmt: skip
    f.timeout_seconds = c3.number_input("Timeout (s)", 1.0, 120.0, float(f.timeout_seconds))
    c1, c2, c3 = st.columns(3)
    f.retries = c1.number_input("Retries", 0, 10, f.retries)
    f.cache_days = c2.number_input("Re-use fetched pages for (days)", 0, 365, f.cache_days)
    f.max_page_bytes = (
        int(c3.number_input("Max page size (MB)", 1, 50, max(1, f.max_page_bytes // 1_000_000)))
        * 1_000_000
    )
    st.caption(
        "robots.txt is always respected; pages behind logins, paywalls or CAPTCHAs are skipped, never bypassed."
    )
    cfg.extract.skip_listing_pages = st.checkbox(
        "Skip listing/category pages", cfg.extract.skip_listing_pages
    )
    cfg.extract.keep_translations = st.checkbox(
        "Keep both language versions when a site has the same article in Ukrainian and Russian",
        cfg.extract.keep_translations,
        help="Off: only the version in the preferred (first) language is kept.",
    )
    cfg.extract.near_duplicate_distance = st.slider(
        "Near-duplicate sensitivity (SimHash distance; higher catches looser copies)", 0, 20,
        cfg.extract.near_duplicate_distance,
    )  # fmt: skip

    st.markdown("**JavaScript-heavy pages (Playwright)**")
    pw = playwright_available()
    f.use_playwright = st.checkbox("Render pages in a headless browser when plain extraction finds too little",
                                   f.use_playwright, disabled=not pw and not f.use_playwright)  # fmt: skip
    if not pw:
        st.caption("Not installed. In the project folder run:")
        st.code("make install-browser", language="bash")
    st.markdown("**PDF files**")
    pdf = pdf_available()
    f.enable_pdf = st.checkbox(
        "Fetch and extract PDF documents", f.enable_pdf, disabled=not pdf and not f.enable_pdf
    )
    if not pdf:
        st.code("uv sync --extra pdf", language="bash")
    f.user_agent = st.text_input("User-Agent", f.user_agent)

# --------------------------------------------------------------------------- ranking & domains
with tabs[4]:
    r = cfg.rank
    emb = embeddings_installed()
    r.use_embeddings = st.checkbox(
        f"Semantic ranking with local embeddings ({r.embedding_model})"
        + ("" if emb else " (not installed)"),
        r.use_embeddings,
    )
    st.markdown("**Score weights** (relative; they are normalised)")
    w = r.weights
    cols = st.columns(6)
    w.bm25 = cols[0].number_input("Keywords (BM25)", 0.0, 100.0, float(w.bm25))
    w.semantic = cols[1].number_input("Meaning (semantic)", 0.0, 100.0, float(w.semantic))
    w.title_headings = cols[2].number_input("Title & headings", 0.0, 100.0, float(w.title_headings))
    w.freshness = cols[3].number_input("Freshness", 0.0, 100.0, float(w.freshness))
    w.depth = cols[4].number_input("Depth", 0.0, 100.0, float(w.depth))
    w.metadata = cols[5].number_input("Metadata", 0.0, 100.0, float(w.metadata))
    st.markdown(
        "**Trusted domains**: one per line as `domain bonus`, e.g. `developer.mozilla.org 10`"
    )
    trusted_txt = st.text_area(
        "Trusted domains",
        "\n".join(f"{k} {v:g}" for k, v in r.trusted_domains.items()),
        label_visibility="collapsed",
    )
    trusted: dict[str, float] = {}
    bad_lines = []
    for line in trusted_txt.splitlines():
        if not line.strip():
            continue
        m = re.match(r"^\s*(\S+)\s+(-?\d+(?:\.\d+)?)\s*$", line)
        if m:
            dom = parse_domain_list(m.group(1))
            if dom:
                trusted[dom[0]] = float(m.group(2))
        else:
            bad_lines.append(line)
    if bad_lines:
        st.warning("Ignored lines (expected `domain number`): " + ", ".join(bad_lines))
    r.trusted_domains = trusted
    blocked_txt = st.text_area(
        "Always blocked domains (one per line)", "\n".join(r.blocked_domains)
    )
    r.blocked_domains = parse_domain_list(blocked_txt)
    r.ukrainian_site_bonus = st.number_input(
        "Bonus points for Ukrainian sites (.ua + list)", 0.0, 50.0, float(r.ukrainian_site_bonus)
    )

# --------------------------------------------------------------------------- languages
with tabs[5]:
    st.write("Languages offered on the search page, with the rule-based query templates used for each. "
             "`{kw}` is replaced by the primary keyword.")  # fmt: skip
    lang_df = pd.DataFrame(
        [{"code": k, "name": v, "templates": " ; ".join(cfg.query_templates.get(k, ["{kw}"]))}
         for k, v in cfg.languages.items()]
    )  # fmt: skip
    edited = st.data_editor(
        lang_df, num_rows="dynamic", hide_index=True, width="stretch",
        column_config={
            "code": st.column_config.TextColumn("Code (ISO 639-1)", max_chars=5, required=True),
            "name": st.column_config.TextColumn("Name", required=True),
            "templates": st.column_config.TextColumn("Query templates (separated by ;)", width="large"),
        },
    )  # fmt: skip
    langs_new: dict[str, str] = {}
    templates_new: dict[str, list[str]] = {}
    for _, row in edited.iterrows():
        code = str(row.get("code") or "").strip().lower()
        if not code:
            continue
        langs_new[code] = str(row.get("name") or code).strip()
        tpl = [t.strip() for t in str(row.get("templates") or "").split(";") if t.strip()]
        templates_new[code] = [t for t in tpl if "{kw}" in t] or ["{kw}"]
    if langs_new:
        cfg.languages = langs_new
        cfg.query_templates = templates_new

# --------------------------------------------------------------------------- writing
with tabs[6]:
    st.write(
        "The **Write Article** page sends the articles you pick to the Claude API, which writes "
        "one new article from them. Get a key at "
        "[console.anthropic.com](https://console.anthropic.com/settings/keys) (pay per use; "
        "add credits under Billing and set a monthly limit there). The key is saved only to "
        "`.env`."
    )
    has = bool(secrets.get("anthropic"))
    c1, c2, c3 = st.columns([3, 1, 1])
    new_key = c1.text_input(
        f"Claude API key {'(set ✓)' if has else '(not set)'}", type="password",
        key="key-anthropic", placeholder="sk-ant-… (paste to replace)" if has else "sk-ant-…",
    )  # fmt: skip
    if c2.button("Save key", key="save-anthropic", disabled=not new_key.strip()):
        write_env_key("anthropic_api_key", new_key.strip())
        st.toast("Claude API key saved to .env")
        st.rerun()
    if has and c3.button("Remove", key="rm-anthropic"):
        write_env_key("anthropic_api_key", "")
        st.rerun()

    wr = cfg.writer
    model_ids = list(MODELS)
    if wr.model not in model_ids:
        model_ids.append(wr.model)
    c1, c2 = st.columns(2)
    wr.model = c1.selectbox(
        "Model", model_ids, index=model_ids.index(wr.model),
        format_func=lambda m: f"{MODELS[m][0]} · ${MODELS[m][1]:g} / ${MODELS[m][2]:g} per 1M tokens"
        if m in MODELS else m,
    )  # fmt: skip
    efforts: list[Any] = ["low", "medium", "high", "xhigh", "max"]
    wr.effort = c2.select_slider(
        "Effort (more = more careful, slower, costs more)", efforts, value=wr.effort,
    )  # fmt: skip
    c1, c2, c3 = st.columns(3)
    wr.max_sources = c1.number_input("Max sources per article", 1, 30, wr.max_sources)
    wr.max_overlap_percent = c2.number_input(
        "Originality limit: max % of 8-word phrases shared with one source", 0.0, 100.0,
        float(wr.max_overlap_percent), step=1.0,
    )  # fmt: skip
    wr.max_tokens = c3.number_input("Max output tokens", 2000, 128000, wr.max_tokens, step=1000)
    wr.answer_words = st.number_input(
        "Short answers from all sources together (words; whole articles are never sent)",
        100, 3000, wr.answer_words, step=100,
    )  # fmt: skip
    c1, c2 = st.columns([3, 1])
    wr.research = c1.checkbox(
        "Research the topic on the web by default (Claude checks facts and finds newer info)",
        wr.research,
    )
    wr.max_searches = c2.number_input("Max searches per article", 1, 20, wr.max_searches)
    st.markdown("**Company, author and cases** (used in every article; editable per article)")
    wr.company_about = st.text_area("About the company (for the call to action)", wr.company_about)
    wr.strengths = st.text_area(
        'Our strengths (only true, checkable things; no guarantees or "the best")',
        wr.strengths,
        placeholder="напр.: адвокати, які спеціалізуються лише на військовому праві; "
        "онлайн-консультації по всій Україні; супровід від скарги до суду",
    )
    wr.author = st.text_input(
        "Author / expert", wr.author,
        placeholder="Адвокат …, … років практики у військовому праві",
    )  # fmt: skip
    wr.cases = st.text_area(
        "Our cases (real examples of our work, one per paragraph, without personal data). "
        "Claude uses only what is written here and never invents cases.",
        wr.cases, height=150,
    )  # fmt: skip
    wr.style_sample = st.text_area("Sample of our text, for the tone (optional)", wr.style_sample)
    c1, c2 = st.columns(2)
    wr.meta = c1.checkbox("Meta title and description before each article", wr.meta)
    wr.faq = c2.checkbox("«Часті питання» (FAQ) block at the end", wr.faq)
    wr.ai_search = st.checkbox(
        "Write for AI search too (Google AI Overviews, ChatGPT, Perplexity): answer-first "
        "sections, self-contained paragraphs, question headings",
        wr.ai_search,
    )
    wr.images = st.checkbox(
        "Ask Claude for 3 WEBP images (hero + 2 infographics or illustrations) with keys in the alt",
        wr.images,
    )
    wr.image_style = st.text_area("Our image style (colours, photo vs. infographic look)",
                                  wr.image_style, disabled=not wr.images)  # fmt: skip
    wr.examples = st.checkbox(
        "Include the «topic & intent» and «form» rules in the prompt (tables, bold, openers…)",
        wr.examples,
    )
    st.markdown("**Prompt templates** (article types offered on the Write page)")
    tpl_df = pd.DataFrame([{"name": t.name, "instructions": t.instructions} for t in wr.templates])
    tpl_edited = st.data_editor(
        tpl_df, num_rows="dynamic", hide_index=True, width="stretch",
        column_config={
            "name": st.column_config.TextColumn("Name", required=True),
            "instructions": st.column_config.TextColumn("Instructions for Claude", width="large"),
        },
    )  # fmt: skip
    new_tpls = [
        PromptTemplate(
            name=str(r["name"]).strip(), instructions=str(r.get("instructions") or "").strip()
        )
        for _, r in tpl_edited.iterrows()
        if str(r.get("name") or "").strip() and str(r.get("name")) != "nan"
    ]
    if new_tpls:
        wr.templates = new_tpls

# --------------------------------------------------------------------------- website
with tabs[7]:
    site = cfg.site
    st.write(
        "Your site is used to avoid writing a second article for a topic you already cover, to "
        "add internal links to new articles, and for rank tracking. Pages are read from the "
        "site's sitemap (robots.txt is respected)."
    )
    site.url = st.text_input("Your site address", site.url, placeholder="https://moepravo.ua")
    c1, c2 = st.columns(2)
    site.max_pages = c1.number_input("Max pages to read from a sitemap", 10, 5000, site.max_pages)
    site.rank_pages = c2.number_input(
        "Rank tracking depth (result pages of 10)", 1, 5, site.rank_pages
    )
    site.track_weekly = st.checkbox("Check positions of tracked keywords once a week",
                                    site.track_weekly)  # fmt: skip
    comp = st.text_area(
        "Competitors (one domain per line) for the gap analysis",
        "\n".join(site.competitors), placeholder="actum.com.ua\nzahist.ua",
    )  # fmt: skip
    site.competitors = parse_domain_list(comp)
    st.markdown("**Legal freshness check** (Claude API with web search, ~$0.05–0.15 per article)")
    c1, c2 = st.columns(2)
    site.freshness_auto = c1.checkbox(
        "Check reviewed/published drafts automatically", site.freshness_auto,
        help="Off: check from the Drafts page with a button.",
    )  # fmt: skip
    site.freshness_days = c2.number_input("Every N days", 7, 365, site.freshness_days)
    site.batch_cost_limit = st.number_input(
        "Content plan: max $ per «Write next» run",
        0.1,
        100.0,
        float(site.batch_cost_limit),
        step=0.5,
    )

    st.markdown("**Google Search Console** (free: real clicks, impressions, positions, queries)")
    gsc_file = secrets.gsc_credentials_file or ""
    data_dir = cfg.db_path.parent
    redirect = _redirect_uri()
    signed_in = bool(gsc_file) and Path(gsc_file).name == "gsc-token.json"
    with st.expander("How to connect: sign in with Google (about 10 minutes, once)",
                     expanded=not gsc_file):  # fmt: skip
        st.markdown(
            "In [Google Cloud Console](https://console.cloud.google.com/), project with the "
            "**Google Search Console API** enabled:\n"
            "1. **APIs & Services → OAuth consent screen** (Google Auth Platform): **Get started**. "
            "App name: ContentFetch, your e-mail; Audience: **External**; finish.\n"
            "2. **Audience**: under Test users press **Add users** and add your Google e-mail "
            "(the one with access to Search Console). Then press **Publish app** → Confirm, so "
            "the sign-in doesn't expire every 7 days (no review is needed for your own use).\n"
            "3. **Clients** (or Credentials) → **Create client** → type **Web application**. "
            "Under **Authorised redirect URIs** add exactly:"
        )
        st.code(redirect, language=None)
        st.markdown(
            "4. **Create**, then download the JSON (⬇ next to the client) and upload it below.\n"
            "5. Press **🔐 Sign in with Google**, choose your account, allow read-only access. "
            "Google may say the app isn't verified: **Advanced → Go to ContentFetch** (it's "
            "your own app).\n"
            "6. Back here: pick your property and **💾 Save settings**."
        )
    up = st.file_uploader("OAuth client (.json)", type=["json"], key="gsc-oauth-client")
    if up is not None and st.button("Save the client file"):
        dest = data_dir / "gsc-oauth-client.json"
        dest.write_bytes(up.getvalue())
        dest.chmod(0o600)
        try:
            read_client(str(dest))
        except GscError as e:
            dest.unlink()
            st.error(str(e))
        else:
            write_env_key("gsc_oauth_client_file", str(dest))
            st.toast("Client saved")
            st.rerun()
    if secrets.gsc_oauth_client_file:
        try:
            client = read_client(secrets.gsc_oauth_client_file)
        except GscError as e:
            st.error(str(e))
        else:
            state = secrets_token()
            (data_dir / "gsc-oauth-state").write_text(state)
            st.link_button("🔐 Sign in with Google" + (" again" if signed_in else ""),
                           sign_in_url(client, redirect, state),
                           type="secondary" if signed_in else "primary")  # fmt: skip
            st.caption("Opens Google in a new tab; after you allow access it comes back to "
                       "Settings there.")  # fmt: skip
    with st.expander("Other way: service account key"):
        st.caption("If Search Console accepts the service account's e-mail as a user.")
        key_up = st.file_uploader("Service account key (.json)", type=["json"], key="gsc-key")
        if key_up is not None and st.button("Save the key file"):
            import json as _json

            try:
                data = _json.loads(key_up.getvalue())
                assert data.get("type") == "service_account" and data.get("client_email")
            except Exception:
                st.error("This isn't a service account key file.")
            else:
                dest = data_dir / "gsc-key.json"
                dest.write_bytes(key_up.getvalue())
                dest.chmod(0o600)
                write_env_key("gsc_credentials_file", str(dest))
                st.toast("Key saved")
                st.rerun()
        if gsc_file and not signed_in:
            st.caption(f"Add this e-mail in Search Console: `{service_email(gsc_file) or '?'}`")
    if gsc_file:
        st.caption("Connected with " + ("your Google sign-in" if signed_in else "a service account")
                   + f" · `{gsc_file}`")  # fmt: skip
        if st.button("Check connection"):
            try:
                st.session_state["gsc-sites"] = Gsc(gsc_file, "-").sites()
            except GscError as e:
                st.error(str(e))
        found = st.session_state.get("gsc-sites")
        if found is not None and not found:
            st.warning("Connected, but this account sees no Search Console properties.")
        options = list(
            dict.fromkeys([*(found or []), *([site.gsc_property] if site.gsc_property else [])])
        )
        if options:
            site.gsc_property = st.selectbox(
                "Search Console property", options,
                index=options.index(site.gsc_property) if site.gsc_property in options else 0,
            )  # fmt: skip
        else:
            site.gsc_property = st.text_input(
                "Search Console property", site.gsc_property,
                placeholder="sc-domain:moyepravo.com.ua  or  https://moyepravo.com.ua/",
            )  # fmt: skip
        if st.button("Disconnect Search Console"):
            write_env_key("gsc_credentials_file", "")
            st.rerun()

# --------------------------------------------------------------------------- maintenance
with tabs[8]:
    with engine().connect() as conn:
        n, size = conn.execute(
            text("SELECT count(*), coalesce(sum(length(body)), 0) FROM pagecache")
        ).one()
    st.write(f"Page cache: {n} pages, {size / 1_000_000:.1f} MB")
    if st.button("Clear page cache"):
        with engine().begin() as conn:
            conn.execute(text("DELETE FROM pagecache"))
        st.toast("Cache cleared")
        st.rerun()
    st.write(f"Database: `{cfg.db_path}`  \nLogs: `{cfg.log_file}`")

st.divider()
if st.button("💾 Save settings", type="primary"):
    try:
        validated = type(cfg).model_validate(cfg.model_dump())
    except ValidationError as e:
        st.error(f"Not saved: {e}")
    else:
        save_config(validated)
        get_config.cache_clear()
        st.success("Settings saved. New searches use them right away.")
