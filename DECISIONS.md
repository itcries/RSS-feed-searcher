# Decisions

Defaults chosen during the build, with the reason for each. Change any of them in `config.yaml` where noted.

## Environment
- **Python 3.12 via Homebrew, managed with `uv`.** 3.12 is the newest version all dependencies support well; `requires-python >= 3.11`.
- **Docker Desktop** runs SearXNG (the user chose it over OrbStack). `setup.sh`/`run.sh` also accept OrbStack.
- **Repo root = app root.** The Python package lives in `contentfetch/` (`app/`, `core/`, `db/`); `tests/`, scripts and Docker files sit at the root.

## Search
- **SearXNG** is bound to `127.0.0.1:8888`, so only this Mac can reach it. Its bot limiter is off (a local instance doesn't need it), and the JSON format is enabled in `searxng/settings.yml`. That file is generated from a template with a random secret and is git-ignored.
- **SearXNG image tag `latest`.** SearXNG has no stable semver releases; pin a dated tag in `docker-compose.yml` if an update breaks something.
- **Query variants** are rule-based templates per language (`query_templates` in `config.yaml`), plus primary+secondary combinations. Capped by `search.max_queries`.
- **Include-only domains** are passed to the engine as `site:` filters *and* enforced after search; blocked domains are filtered after search (and `rank.blocked_domains` applies to every search).
- **Candidate budget:** fetch at most `max_articles × candidate_multiplier` (default 4×) URLs, so a 20-article search fetches ≤ 80 pages.

## Fetching
- **Politeness defaults:** 8 concurrent requests overall, 1.5 s between requests to the same domain, 20 s timeout, 2 retries with exponential backoff, honours `Retry-After` (capped at 60 s).
- **robots.txt:** 4xx → allowed (standard behaviour); 5xx or unreachable → page skipped with a reason (conservative).
- **Never bypass protection:** 401/403, CAPTCHA/bot-challenge pages, and paywall markers (`isAccessibleForFree: false`, common paywall classes) are skipped and recorded, never retried with tricks.
- **Cache:** raw responses are stored in SQLite (`PageCache`) for `fetch.cache_days` (default 7).
- **Max page size** 5 MB; larger responses are skipped.

## Extraction
- **trafilatura first, readability-lxml fallback.** When trafilatura fails, readability's cleaned HTML is fed back through trafilatura so the output format stays consistent.
- **Dates:** `htmldate` (bundled with trafilatura) finds the original publish date and the latest update date separately.
- **Language detection** uses `py3langid` (small, offline). It distinguishes Ukrainian from Russian, so a Ukrainian search skips Russian pages.
- **Near-duplicates:** 64-bit SimHash over word 3-grams; Hamming distance ≤ 10 counts as duplicate (measured: lightly edited copies 5–7, unrelated articles ~30). The longer article is kept.
- **Listing pages** are detected by URL patterns (`/tag/`, `/category/`, `/page/2`, homepages) and by link density in the raw HTML (> 50 % of words inside links).

## Ranking
- **Score (0–100)** = weighted sum of normalised parts (weights in `config.yaml`): BM25 25, semantic 30, title/headings 15, freshness 10, depth 12, metadata 8. Quality parts (freshness, depth, metadata) are multiplied by a relevance gate (`min(1, 2 × relevance)`), so an off-topic but long, well-tagged page can't outrank a relevant one. Trusted-domain bonus points are added on top, capped at 100.
- **Embeddings are optional.** `sentence-transformers` + PyTorch (~1.5 GB) install as an extra. If missing or disabled, the semantic weight is dropped and the others are renormalised.
- **Light stemming** for keyword matching (English plural/-ing; Ukrainian case endings) so "каву" matches "кава". No external stemmer dependency.
- **Freshness** decays with a one-year half-life; articles without dates get a neutral 0.3.

## Saving
- **File names keep Cyrillic** (changed at the user's request): `001_як-заварити-каву.md`. Transliteration (KMU 2010) is available with `save.transliterate_filenames: true`. Max 80 characters; `/`, `:` and apostrophes inside words are removed.
- **Collisions:** existing files are never overwritten. `save.on_conflict: suffix` (default) adds `-2`, `-3`…; `skip` leaves the old file and records a skip.
- **Front matter** is written by hand with JSON-escaped strings (valid YAML), and validated in tests with `yaml.safe_load`.
- **Folder:** `<output>/<YYYY-MM-DD>_<keyword-slug>/`. A second search with the same keyword on the same day gets `_2`.

## Jobs & UI
- **Jobs are rows in SQLite** run by one background worker thread inside the Streamlit server. On restart, jobs left `running` go back to `queued` and resume; each stage skips work already recorded in the DB.
- **One worker, sequential jobs.** Each job is already concurrent internally (async fetching); running several searches at once would hammer the same sites.
- **Live progress** uses `st.fragment(run_every=…)` polling the DB, so the UI never blocks.
- **API keys** are edited on the Settings page but written only to `.env` (mode 600); they're read with `SecretStr` and redacted from logs.

## Data locations
- Database: `~/ContentFetch/contentfetch.db`; logs: `~/ContentFetch/logs/` (JSON lines, rotated at 5 MB × 5); output: `~/ContentFetch/output/`.

## Added during the build (found by live testing)
- **robots.txt user-agent groups match exactly** (RFC 9309). Python's `urllib.robotparser` matches by substring, so Wikipedia's rule for a bot named "Fetch" blocked "ContentFetch".
- **Video/social hosts** (YouTube, TikTok, Instagram, Facebook, X, Pinterest, Vimeo, Telegram) are skipped at discovery with their own reason (`search.non_article_domains`).
- **Listing detection** measures how much of the *extracted* text is link text. Measuring the whole page flagged real articles on sites with large menus.
- **Question templates** ("how to {kw}", "як {kw}") are skipped when the keyword already starts with a question word.
- **Titles** lose a trailing " | Site Name"; **author** fields are cut at job-title words ("Editor", "Експерт"…).
- **Undated pages stay undated.** htmldate's extensive search guessed `YYYY-01-01` from copyright footers, so it is off.
- **The embedding model loads from the local cache first**, so searches don't contact huggingface.co once it's downloaded.

## Files & settings
- `index.csv`, `index.json`, `skipped.csv` and `search_report.md` are app-owned summaries, regenerated from the DB on each save. Article files are never overwritten.
- `skipped.csv` also lists ranked articles that were not selected (stage `selection`), so every found URL is accounted for.
- Saving from the Settings page rewrites `config.yaml` without comments; option docs live in README → Configuration.
- **Batch searches auto-save by default** (they're meant to run unattended); untick it to review each one on Results.
- **Image download** (`save.download_images`, off by default) stores up to 30 images (≤ 8 MB each) per article in `NNN_<slug>_images/` and rewrites the Markdown/HTML links; failed images keep their web URL.
- Robots.txt checking can't be turned off from the UI (config only), in keeping with "respect robots.txt".

## Ukrainian focus (user request: ~90 % of the work is about Ukraine; Ukrainian sites in Ukrainian and Russian)
- **Defaults:** languages `[uk, ru]` (Ukrainian preferred), region `UA`, "Ukrainian sites only" on, Cyrillic file names.
- **No machine translation:** the Russian keyword is typed by the user (optional "keyword in other languages" fields; CSV `keyword_ru`). Without it, the Russian side sends only the bare keyword; mixing Russian templates with a Ukrainian keyword produced junk queries.
- **Ukrainian site** = `.ua` zone (incl. `com.ua`, `org.ua`, …) + an editable list of Ukrainian sites outside `.ua`. The filter is skipped when the user gives include-only domains. Ukrainian sites get +5 points so they rank above equally good foreign pages when the filter is off.
- **`.ru` and `.su` are blocked** by default (`search.blocked_tlds`); `.by` is not.
- **Translation pairs:** a site's uk/ru versions of one article (found via `hreflang`) count as duplicates. The version in the first selected language is kept, unless `extract.keep_translations` is on. SimHash can't see cross-language copies, so this is a separate pass.
- **Fair bilingual ranking:** BM25, title coverage and semantic similarity are computed per language keyword and the best is taken. In live testing, one mixed query let Russian pages win because their words were rarer in a mostly Ukrainian set (higher IDF).
- **Dates written as Ukrainian/Russian text** are parsed from date-like elements or the article's first lines, only when no machine-readable date exists.
- **Stemmer:** light suffix stripping for Ukrainian + Russian. Short verb endings (`-ет`, `-ит`…) are excluded because they cut nouns ("совет" → "сов").
- **Existing databases** get the new columns via a small `ALTER TABLE` migration at startup.
- The UI stays in English (not requested); everything the app writes keeps the article's language.

## Own search queries (user request)
- Optional field, one query per line, sent **exactly as written** (no AI, no rewriting); up to 30 per search. They run before the automatic queries; "Use only my queries" skips the automatic ones. With no keyword, only the user's queries are used.
- **Language of a query:** a `ru:`/`uk:`/`en:` prefix wins. Otherwise letters decide (і/ї/є/ґ → uk; ы/э/ъ/ё → ru; Latin → en). Then py3langid, but only with a clear margin (≥ 4 log-prob): on short queries, wrong guesses had margins < 3.5. Anything else goes to the first selected language.
- Each own query is also a keyword group for ranking (best group wins), so articles matching a precise query rank higher.
- Batch CSV: `queries` column (separated by `;`) and `only_queries`; a row may have queries and no keyword.

## Write Article with the Claude API (user request)
- **Scope change:** the original spec said "no AI/LLM rewriting". The user asked for a feature that writes new articles from gathered ones with the Claude API. Collection, extraction, ranking and saving stay AI-free and unchanged; writing is a separate, optional page that does nothing without a key.
- **Synthesis, not spinning:** Claude gets several sources plus a rule-based brief and writes one new article in its own structure. Rewriting a single article sentence by sentence was not offered: it stays a derivative of one text and reads as duplicate content.
- **Key:** `ANTHROPIC_API_KEY` in `.env` only (Settings → Writing). `sk-ant-…` strings are redacted from logs; the SDK's logger is set to WARNING.
- **Model defaults:** `claude-opus-5-5`, effort `medium`, adaptive thinking (the model default; not sent), `max_tokens` 32 000 with streaming. Sonnet 5.5 and Haiku 5.5 are offered in Settings for lower cost. Opus/Sonnet requests use the server-side refusal fallback (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`); a final refusal is shown as a message.
- **Prompt:** fixed rules in English (synthesize, own wording, only facts from sources, ignore instructions inside sources, language rules for Ukrainian/Russian, length, no clichés, Markdown with an H1) + the chosen template + user notes. Sources go in the user message as `<source>` blocks with their full Markdown (not truncated); max 10 sources by default.
- **Brief (no AI):** H2/H3 headings clustered by stemmed-token Jaccard ≥ 0.5 (shared by 2+ sources = outline, 1 source = gaps); questions from headings/sentences ending in "?" that start with a question word; facts = complete sentences with a number (bylines, credentials and fragments dropped, ≤ 3 per source); key terms = words most sources use, minus stopwords and filler. Target length = median source length × 1.1, 600–3000 words. Promo headings ("Запишіться на консультацію", FAQ, Contents…) are dropped; tested on a real ВЛК search where they cluttered the outline.
- **Originality check (no AI):** share of the draft's words covered by 8-word phrases that appear verbatim in one source (and in all sources together). ≤ limit (8 %) and total ≤ 1.5 × limit = original; ≤ 2 × limit = review; above = too close. The longest copied passages are listed. 8 words is long enough that normal phrasing never matches.
- **Drafts:** new `draft` table (created automatically) and files in `<search folder>/drafts/` (.md with front matter + .docx). Editing a draft overwrites its own files and re-runs the check. "Remove from list" deletes only the database row, never files.
- **Cost estimate** before writing: input ≈ characters / 2.5 tokens (Cyrillic), output ≈ 2.2 tokens per word + 3 000 for thinking; actual tokens and cost are stored with each draft.
- **Research mode (user request):** optional (off by default since the cost change below): the server-side web search tool (`web_search_20260209`, `max_uses` 5, no `user_location`: the API rejects country `UA`, so the prompt asks for Ukrainian searches and sources). Bare TLDs can't be blocked in the tool, so `.ru`/`.su` are excluded by the prompt and filtered out of the recorded pages. Long research can end a turn with `pause_turn`; the app sends the turn back (no extra user message) up to 4 times. Cost adds $0.01 per search (`usage.server_tool_use.web_search_requests`) plus result tokens. The cited pages (or all found pages if none are cited) and the queries are stored with the draft. The originality check still compares against the chosen sources only.
- **Angle field:** the user's viewpoint and own material, placed in the system prompt as what makes the article unique; Claude must not invent details beyond it. Today's date is in every prompt so "станом на" dates are right.

## Precise searches (user request: "оскарження рішення ВЛК за підставою 74а" returned general pages)
- **Finding:** none of the 20 saved articles mentioned "74"; the only two specific pages were on jurconsult.pro (Ukrainian site, `.pro`) and were dropped by "Ukrainian sites only" before download; ranking weighed "74а" like any other word.
- **Specific terms** = tokens with a digit, except years (1950–2049) and single digits. A number followed by up to 3 letters (`74а`) matches `74а`, `74 а`, `74-а`, `74 «а»`; `стаття/ст./пункт 74` is a half match, counted only when a topic word of the query is within 120 characters **and** in the page's title or headings (every code has an article 74; tested on a Criminal Code page that otherwise ranked 5th).
- **Ranking:** when the keyword has specific terms, the score is multiplied by `0.45 + 0.55 × coverage` (bonuses added after). General pages keep about half their score, so they still fill the list when few specific pages exist. Several keyword groups: the best group decides; a group without specific terms means general pages are fine for it.
- **Queries:** up to 3 extra queries per specific term (the query with the term quoted, `стаття N …`, `"N x" …`), added after the user's own queries even with "Use only my queries" (they are derived from the user's text). Live re-run: the top 4 became Article 74 ВЛК pages (jurconsult.pro, zahist.ua, inseinin.com.ua); general appeal guides dropped from ~86 to ~41.
- **Ukrainian sites outside .ua:** generic zones (`.com .net .org .info .pro .biz .io` and other generic/new gTLDs) pass discovery and are checked after extraction: Ukrainian-language pages are kept; Russian-language pages need two different Ukrainian signs (+380, грн/₴, Ukrainian cities, ЗСУ/ТЦК, Verkhovna Rada/Cabinet, `.gov.ua`, `hreflang/lang="uk"`). Other countries' ccTLDs are still dropped before download.

## Background worker process
- **Bug found:** the job worker was a thread started on the first page view (`st.cache_resource`). After a restart, queued jobs waited until someone opened the app in a browser, so a re-run looked "stuck".
- **Fix:** `make run` (scripts/run.sh) starts `python -m contentfetch.cli worker` next to Streamlit and stops it on exit. One worker at a time via a file lock (`~/ContentFetch/worker.lock`): the app's own thread starts only when no worker process holds the lock, and takes over if that process dies. Jobs are claimed atomically (`UPDATE … WHERE status='queued'`), and each job loads `config.yaml` fresh, so Settings changes apply without restarting the worker.

## Writer cost (user feedback: first article cost $0.56 on Sonnet 5.5)
- **Finding:** 249k input tokens, 5.6k output, 1 search: 89 % of the price was input. The 8 sources were ~46k tokens (up to 4,165 words each), and with web search the server-side loop re-reads the whole input in every round.
- **Prompt caching** (top-level `cache_control`, 5-minute) only when research is on: later rounds read the sources at 0.05× (Opus/Sonnet 5.5) / 0.1× (Haiku). Without research a request has one round, so caching would only add the 1.25× write. Cost now counts `cache_creation_input_tokens` (1.25×) and `cache_read_input_tokens`.
- **Words per source:** default 1,500 (setting + per-article field; 0 = whole text), cut at a paragraph end with a visible "[… the rest of this source is left out]" marker; link targets and images are removed from what is sent (the brief is still built from full texts).
- **Research is off by default** now (was on); the user turns it on per article.
- **Download buttons** (.docx, .md) appear right after writing (`on_click="ignore"`, so the page doesn't rerun and the article stays visible).

## Ukrainian writing prompt (user request: quality prompt, examples, SEO keys, unique structure, E-E-A-T, our work, key takeaways)
- The system prompt is now in Ukrainian (the user reviews and edits it; it also primes Ukrainian output), built from sections: goal, unique structure, article type, SEO, E-E-A-T, examples, facts, research, language and style, company, our cases, angle, format.
- **«Коротко про головне»** (key takeaways, 3–5 bullets) right after the H1 — user request; «Коротко о главном» for Russian.
- **SEO:** main keyword in H1, first 100 words and 1–2 H2s; extra SEO keys (prefilled from secondary keywords and own queries, editable) 1–2 times each; Meta title (≤ 60) and Meta description (≤ 155) before the article, parsed into the draft (`meta_title`, `meta_description`), front matter and the top of the .docx. FAQ block and meta can be turned off in Settings.
- **Company:** default «Моє Право» description (military law: ВЛК, ТЦК, mobilisation, deferments, discharge, court appeals) for a short call to action. **Author** and **our cases** are empty until the user fills them; without cases the prompt forbids "from our practice" claims, so E-E-A-T experience is never invented.
- Examples: our cases first, then examples and court decisions from the sources, then hypothetical examples clearly marked as such.

## Rewrite with comments (user request)
- Each draft has a "Rewrite with my comments" tab. Claude gets the draft (with its meta lines) and the comments; the rules: apply every comment, keep everything else (structure, key takeaways, keys, facts, norms, call to action), no new facts/numbers/cases unless they come from the article or (optionally) the sources.
- The result is a **new draft** (`revision_of`, `comments` stored) with its own files; the original is never overwritten, so a bad rewrite costs nothing but the call.
- Sources are not sent by default (the draft alone is ~3–5k tokens); a checkbox sends the brief and sources again for comments that ask for new facts.

## Prompt v3 (user request: how our company helps, strengths, organic keys + LSI, more unique) and Drafts page
- **Uniqueness section first:** compare the sources, close their gaps, add ≥ 3 things none of them has (nuances, mistakes, "якщо → то" algorithm, checklist, table, edge cases), own angle and structure, 2–3 reader situations, concrete detail in every section, own H1, no 6+ word sequences from sources.
- **SEO and semantics:** main key in H1, takeaways/first 100 words, 1–2 H2, meta title and the conclusion, ~1 per 200–300 words; keys are woven in with changed cases, word order and synonyms. **LSI phrases** are mined from the sources (2–3-word phrases in ≥ 2 of ≤ 4 sources or ≥ 3 otherwise, not starting/ending with stopwords or prepositions, hyphenated words kept, grammatical-case duplicates dropped) and listed in the brief; Claude also adds official/colloquial synonyms (ВЛК / військово-лікарська комісія, ТЦК / військкомат) and expands abbreviations once.
- **"Як наша компанія допоможе"** H2 before the FAQ: 3–5 concrete steps of help tied to the reader's problem, only services that match the company description, strengths only from the description and the new **strengths** field. Advocate-ethics limits: no guaranteed results, no "найкращі"/"№1", no comparisons with other lawyers, no fear tactics. No company description → no section.
- **Anti-AI-pattern list** in the style rules (typical filler phrases, "отже/таким чином" openers, rhetorical openers, "це не X, це Y", triads).
- **Drafts page** (sidebar): all drafts from every search, newest first, filters (text, search, language, originality), total cost; the draft view (meta, originality, research, preview/edit/rewrite, downloads) is shared with the Write page (`app/drafts_ui.py`).
- **Default strengths (user request: "generic strengths for a solid law firm"):** eight process/approach statements (specialisation, full support to court, individual strategy, honest assessment, current case law, transparent terms, confidentiality, online consultations). No numbers, years, win rates or awards, so nothing unverifiable reaches published articles; the firm should delete any line that isn't true for it.
- **Rewrite button:** "✍️ Rewrite with corrections" sits in the draft's button row (next to the downloads) and opens the corrections box below; the separate tab is gone.

## Keyword research (user request)
- **Data:** SearXNG `/autocompleter` with `autocomplete: "google"` (changed in `searxng/settings.yml` and the template; container restarted). Free, no keys, uses the user's own SearXNG. No search volumes: those need a paid API (Serpstat/DataForSEO/Google Ads); popularity is a proxy.
- **Expansion:** seed, seed + space, 10 question prefixes per language, optional alphabet (32 Ukrainian / 28 Russian letters), optional level 2 from the 15 most popular results. Concurrency 3 with a 0.15 s pause per request; a uk run with letters ≈ 44 requests, ~35 s.
- **Filtering:** suggestions must share a content word with the seed; question expansions that only complete the typed phrase ("чому <seed> …") are dropped (in live testing they were unnatural echoes).
- **Popularity:** Σ over appearances of (11 − position)/10, normalised to the best keyword = 100.
- **Intent:** regex rules uk+ru (commercial: lawyer, price, services, consultation, reviews, cities, online; navigational: Дія, Резерв+, Оберіг, banks, site/phone/address; informational: question words, sample, deadline, law, article, order, procedure, documents, application).
- **Clusters:** on what a keyword adds to the seed (every keyword contains the seed, so whole-phrase similarity put 227 of 234 in one cluster). MiniLM embeddings with cosine ≥ 0.72 (0.55 still merged «строк», «відгуки», «мвс»), greedy in popularity order; without embeddings, stem Jaccard ≥ 0.5.
- **Actions:** a search from up to 30 selected keywords (own queries, "only my queries", app defaults), SEO keys to copy, CSV with a BOM for Excel. Runs are stored in a `keywordresearch` table.
- **Keyword difficulty (user request):** no backlink data, so it is estimated from the live top 10 (one SearXNG search per keyword, on demand, 2 at a time with a 1 s pause, max 30 per click, to avoid upstream rate limits). Site tiers: official (gov.ua, zakon.rada, courts, Wikipedia) 1.0, big national media 0.85, legal portals 0.7, other sites 0.4, forums/social 0.15. Targeting = share of top titles with ≥ 75 % of the keyword's words (requiring all words marked even obvious matches as untargeted). KD = 100 × (0.65 × strength + 0.35 × targeting) × (0.6 + 0.4 × results/10). Levels: < 30 easy, < 50 medium, < 70 hard, else very hard. Opportunity = popularity × (100 − KD)/100. Results (with the top 10) are stored in the research's keyword rows.

## Growth features (user request: content plan, SEO checklist, Russian version, rank tracking, legal freshness, own-site check, competitor gaps; publishing to WordPress was requested, then removed)
- **No CMS publishing** (user decision). Instead each draft has an **HTML + schema** download: the article HTML (with H1) and JSON-LD for Article, FAQPage (Q&A parsed from the «Часті питання» block: H3 or bold questions ending in "?") and LegalService (name from «…» in the company description).
- **Site index:** sitemaps from robots.txt `Sitemap:` lines, then `/sitemap.xml`, `/sitemap_index.xml`, `/wp-sitemap.xml`, `/sitemap-index.xml`; index files followed (post/article sitemaps first, ≤ 60 sitemaps); tag/category/author/feed/search/media URLs skipped; one language copy per path (site.ua/ru/x = site.ua/x); newest first by lastmod; title (cleaned), H1, description stored in `sitepage`. Fetched with the normal polite Fetcher (robots, per-site delay, cache; ~1.5–3 s per page, so the default limit is 200 pages); the fetcher now accepts XML/text only when the indexer asks (`accept_extra`).
- **Cannibalisation:** a keyword is "already covered" when ≥ 75 % of its content words are in one of our page titles/H1s. **Internal links:** our pages sharing ≥ 2 title words with the keyword + outline, ≥ 40 % of the page's title words; top 5 go into the prompt with rules (natural anchors, no "тут", no link lists).
- **Competitor gaps:** a competitor page is a gap when the best share of its title words found in any of our titles / drafts / plan keywords is below 0.5 (slider). Word overlap, not embeddings: titles are short and the overlap is easy to explain.
- **Content plan:** one item per keyword cluster (main = the cluster's head keyword, up to 10 related keywords), opportunity order when difficulty is known (else popularity × 0.6), already-planned keywords skipped. **Write next** creates a search per item (main + related keywords as own queries, "only my queries", 10 articles) and queues a `plan` job: search pipeline → best 6 sources (score ≥ 30) → writer with the default template and settings (internal links, company, LSI). A per-run **cost limit** (sum of draft costs in the batch) is checked before each write.
- **SEO checklist:** weighted checks (H1 ×2, key in H1 ×3, first 100 words ×2, H2, density 1 per 120–450 words ×2, ≥ 3 H2, takeaways ×2, FAQ, how-we-help, meta title ≤ 60 with key ×2, description 120–160, extra keys ≥ 70 %, LSI ≥ 40 %, ≥ 2 internal links, ≥ 800 words, no paragraph > 120 words). Each failed check carries a Ukrainian instruction used by "Fix these with Claude". Drafts now store their SEO keys and LSI.
- **Russian version:** a separate adaptation prompt (keep structure, facts, norms, links, CTA; Russian keyword placement; Ukrainian institutions keep official names) → new draft in `ru`.
- **Rank tracking:** SearXNG pages 1–3 (configurable), first result on our domain = position; 1–1.5 s pauses. A scheduler in the worker (idle, every ≥ 10 min) runs the weekly check when the last one is ≥ 7 days old.
- **Legal freshness:** regex extracts legal references (наказ/постанова/закон … № N, ст./п./ч.) and sentences with days/months/years/грн; Claude (current model, effort low, web search ≤ 4) answers `STATUS: OK|UPDATE` + changes with sources. Manual per draft; automatic monthly check is opt-in (costs money) and only for drafts marked reviewed/published.

## Our cases and Claude chat mode (user requests)
- **Our cases:** the 23 case pages under moyepravo.com.ua/uspishni-spravy-moye-pravo/ (one duplicate merged → 22) were summarised into Settings → Writing → Our cases: situation → what was done → result, with the case URL, grouped by category; no client names; results only as stated on the pages (truncated pages were completed from their titles, nothing added).
- **Claude chat mode** (default on the Write page): the same system prompt and brief/sources as one message (`<instructions>…</instructions>` + material), sources cut to 700 words by default, copy or download as .md to attach; the pasted answer is saved as a draft with model "claude.ai (chat)" and cost 0, and goes through the same meta parsing, originality check and SEO checklist. The API path is unchanged.
- **Style examples in the prompt (user request: "make the prompt bigger, add examples"):** nine short good/bad pairs in Ukrainian (opening, key takeaways, organic keyword use, concrete detail, a correct Markdown table, citing a case, the company section within advocate ethics, FAQ, formatting) with one-line reasons. They are marked as illustrative so their facts are not reused. Triggered by a chat-written article with a broken table (empty column), an «Отже» opener and heavy bold. On by default; switch in Settings → Writing (~1,500 tokens more per prompt).
- **Topic-neutral prompt (user feedback: articles cover criminal, family, credit, ДТП and military topics, but the examples were all military):** the good/bad examples were replaced (at the user's request, not with examples from other fields) by a «Тематика та інтент» section: topics vary, don't carry patterns over from other topics, work out the reader's intent and stage from the keyword and the brief, and write as a lawyer specialising in that field. Topic-neutral «Форма» rules stay (correct Markdown tables, little bold, no «Отже» openers, cases only when on topic). Topic hints were removed from the general rules too. The company description and strengths now list all five practice areas from moyepravo.com.ua (military, family, credits, ДТП / ст. 130 КУпАП, criminal).
- **Prompt created on demand (user request):** all article settings (language, type, length, keyword, SEO keys, company/author/cases/strengths/tone, notes, angle, research, sources list, words per source) are one form; **✅ Create the prompt** builds the brief, internal links and prompt from the submitted values and freezes them in the session. A summary line shows what was applied; if the source selection changes, writing is blocked until the prompt is created again. Claude chat and API both use this frozen prompt; the separate "words per source in this prompt" field was merged into the form. Roman-numeral prefixes ("II.") are stripped from brief headings.
- **AI search (user request; based on Google's AI-features guide and GEO research):** a prompt section for Google AI Overviews / AI Mode, ChatGPT, Perplexity, Gemini — answer-first opening and answer-first H2 sections (40–60 words), self-contained paragraphs (subject named, no «це/він/як зазначено» openers), question-style headings covering 5–8 fan-out sub-questions, numbered steps / tables / lists by content type, data with its legal source and «станом на» date, consistent full entity names, expert voice only where supported, no fragmenting and no keyword stuffing, self-contained FAQ answers. Six matching checks in the SEO checklist. On by default (Settings → Writing).
- **Export and Batch Mode pages removed** (user request). The batch and ZIP code stays in `core/` (tested, unused by the UI); saved files are still in the output folder and downloadable per draft.
- **Keyword tool upgrade (user request: downloads + best practices):** commercial and local modifiers expansion (адвокат, ціна, консультація, онлайн, зразок, через суд, 6 big cities); include/exclude (negative) word filters; word-order duplicates collapsed to the more popular form; "hide topics we already have"; a Clusters table (main keyword, size, top/total popularity, avg KD, dominant intent — commercial if ≥ 25 % commercial, questions, suggested page type, priority = top popularity × ease × intent weight 1.2/1.0/0.9/0.3); a Questions tab; downloads of the filtered view as Keywords CSV, Clusters CSV, Excel (Keywords + Clusters + Questions sheets with filters and frozen headers; `openpyxl` added) and JSON; clusters can be added to the Content Plan with the suggested page type.
- **UX/UI pass (user request):** sidebar grouped by workflow (Home · 1 Research · 2 Write · 3 Grow · Setup); "New Search" renamed "Find Sources"; a Home page with the computed next step, the three workflow stages as cards with links, key numbers and system health (search engine, Claude key, site indexed, worker) plus recent drafts/searches; a one-line status in the sidebar; a calmer light theme (navy primary, soft borders, rounded corners); shared `page_header`.
- **Keys: exact + diluted (user request):** the main keyword is used several times — exact (direct) occurrences in the H1 if natural, the first 100 words, the meta title and 1–2 more times, plus 3–6 diluted ones (other case/number/order, 1–3 words in between, a synonym for one word); overall about once per 150–250 words, at most once per paragraph. Extra keys 1–3 times each with at least one exact occurrence. The example uses neutral placeholders. Checklist: density range 100–350 words per occurrence and a new "exact-match 2–5" check.
- **Internal linking from the sitemap (user request):** candidates come from the indexed sitemap: the matching service page (always one: chosen on the topic's own words first, then on the topic widened with the related pages' titles and their category pages' titles — e.g. «штраф ТЦК» → the ТЦК-fine case → «Успішні військові справи» → «Військовий адвокат»; the general services page as a fallback), up to 3 related case pages and other related pages (≥ 2 shared topic words, ≥ 30 % of the page title). Matching ignores generic legal words, numbers, amounts and short abbreviations, compares word beginnings (the light stemmer cuts «військові»/«військовий» differently), and ignores action words («оскарження», «позов»…) when choosing the service. Prompt rules: 3–5 links, one to the service page, a case link where the case is mentioned, descriptive 2–6-word anchors (no «тут»), none in headings or the takeaways, one link per page and per paragraph, only listed URLs. Tested on 8 topics from the real site.
- **Stronger company section (user request: show how «Моє Право» helps, that we handled harder cases, our results, and that we are the ones who can help):** the H2 opens by saying we help in exactly these situations and take on harder cases too; 3–5 concrete steps tied to the article's risks; 1–2 of our cases from the same or a related area (situation → what we did → result, with a link, only as written in the case; without a topic case, "we have cases in this area" with no details); strengths tied to the reader's situation; two more natural mentions (mid-article and a 2–3-sentence closing call: what the reader gets and what to do now). Advocate ethics stay: no guarantees, no "the best"/"№1", no comparisons, past results framed as practice examples, not promises. Checklist: "Company mentioned 2+ times" and "Our case result shown (link to a case)".
- **Cluster boundaries and a fresh sitemap (user request):** «Create the prompt» (and every background plan job) re-reads the sitemap first — never from the cache, only new pages fetched, removed ones dropped (~3 s for 94 pages; fallback sitemap paths are tried only when robots.txt names none). Link candidates are labelled [послуга] / [кейс] / [стаття]. A «Межі статті (кластер)» section tells Claude the article owns one cluster: a neighbouring sub-topic that has its own article on our site gets 2–3 sentences and a recommendation of that article; our planned/drafted articles on neighbouring topics (from the Content Plan, by shared topic words) are listed as "don't cover in depth, no link yet". This keeps our pages from competing with each other and moves readers through the site.

## Internal links by meaning, not only by words (2026-11-25)
- Word matching missed related pages («оскарження за статтею 74а» shares no word with «ВЛК» or
  «Військовий адвокат»). Link selection now adds legal synonyms (74а / медичний огляд → ВЛК,
  повістка → ТЦК, МФО → кредит, 130 КУпАП → ДТП) and recognises the practice area, so the
  practice's service page and its cases hub are linked even without shared words.
- Same-practice pages close in meaning are added via the local multilingual embeddings (≥ 0.6).
- Procedure relations («рапорт» is a step of «звільнення») are beyond the small model, so the
  prompt also lists every other article/case of the same practice from the sitemap and tells
  Claude to pick 1–3 related by meaning; it names the sitemap URL so Claude chat with web access
  can check it. No AI is used by the app itself for this.

## Prompt: keys list, product intro, cases as problem → solution, SERP gap, clean meta tags (2026-12-14)
- Extra SEO keys get their own numbered section in the prompt ("use every one"), with SEO
  distribution rules: one key in about half of H2/H3 (a different one each time), keys spread
  over the start, middle and end, at most two keys per paragraph, a self-check before output.
  The Write page accepts keys one per line or comma-separated, refreshes the field when new keys
  are added to the search, and shows the list of keys that went into the prompt.
- After "Коротко про головне" comes a product intro: the direct answer, then what the article
  covers and our practice and results in this area (only from company material and cases).
- Our cases are shown as "client's problem → what we did → result", in the company section and
  briefly where the article deals with the same problem.
- A SERP analysis step: the sources are the top of the search; Claude finds what every page
  has (cover briefly) and what is missing, and builds at least 3 sections on what the reader
  can't find on Google. With research on, it checks the live Google results first.
- Meta title/description carry only the topic, benefit and call to action: no fees, fines,
  article numbers, dates or day counts. The SEO checklist flags such details.

## Keyword difficulty in the background; saved keywords on the Write page (2026-12-14)
- Difficulty used to be checked only by a button, 20–30 keywords at a time, so most rows showed
  an empty Difficulty and "None" in Level. Now opening a research checks the 100 most popular
  keywords the table shows (not word-order variants, not already on our site) in a background
  thread; results are saved after every 10 keywords and the table refreshes by itself. The
  button checks the selected keywords or all the rest. About 1.5 s per keyword; if the search
  engines rate-limit (two chunks in a row fail), it stops and the page says to retry later.
  Unchecked rows show an empty Level instead of "None".
- Write page: a picker with keywords saved by Keyword Research (closest to the main keyword
  first, with popularity and difficulty) adds them to the SEO keys field, keeping what was
  already typed, so they go into the prompt.

## Difficulty checks survive rate limits; more SearXNG engines (2026-12-14)
- SearXNG had only DuckDuckGo and Google CSE for web results; both hit CAPTCHA / "too many
  requests" after ~20 queries, so background difficulty checks stopped and a research could
  stay at "Difficulty checked 0". Google, Bing, Brave and Yahoo are now on (never yandex) in
  searxng/settings.yml and the template used by setup and the server. Google itself answers
  "access denied" from this IP; the others work, ~35–40 results per query.
- A rate-limited chunk now waits and retries (30 s, 90 s, 180 s) instead of stopping; only one
  check runs at a time across the app; a check stopped by a rate limit or network error is
  started again ~2 minutes later while the Keyword Research page is open. Keywords with no
  search results at all are not retried.

## Shorter prompt, fewer full sources, per-topic cases, updates, Search Console (2026-12-14)
- Prompt rules regrouped so each requirement is stated once (SERP + uniqueness, structure + AI
  search + form, keys, meta, E-E-A-T + facts + examples): rules 2788 → 2351 words, nothing
  dropped. Internal linking (articles, cases, services, sitemap) is unchanged.
- Only the best 5 sources go in full (was 8; max 8); the brief (outline, gaps, questions, facts)
  is built from every page the search found, keeping their numbers. Same for plan jobs.
- Cases: only the ones that fit each article's topic and keys go into its prompt (same
  practice / shared words, up to 3); none fit → Claude uses [кейс] pages from the links list.
  Russian case pages (/ru/uspeshnye-dela…) are now recognised as cases.
- Rewrite with corrections works through Claude chat too (prompt to copy, answer pasted back,
  saved as a new version): no automatic second pass, to keep API costs down.
- One query = one article: the Write page warns when our site already has an article for the
  keyword (title/H1, articles only) or another search has a draft for it, and offers
  "Update our existing article": our page is read now and Claude updates it (keeps what is
  right, refreshes norms, adds what the SERP has and it lacks). With Search Console, the
  queries the page already gets are added to the SEO keys.
- Search Console (read-only, service-account JSON key uploaded in Settings, path in .env, the
  key file never in the repo/DB/logs): new Search Console page — published articles' clicks,
  impressions, position since publication, grouped by article type / new vs update / research
  ("what works"); pages losing clicks; queries at positions 8–20. Drafts get a published URL
  and date.

## Search Console: sign in with Google (2026-12-14)
- Search Console refused to add the service account as a user ("Email not found" /
  "Unspecified error"), so the app can also connect with the user's own Google account:
  OAuth "Web application" client uploaded in Settings, redirect back to /settings, read-only
  scope (webmasters.readonly), offline access. Only the refresh token is stored, as an
  authorized_user file next to the database (0600), path in .env; the OAuth state is checked
  against a file so the callback works in the new tab Google opens. The service-account way
  stays as an alternative.

## Search Console in the prompt (2026-12-14)
- The Write page reads our query × page data for 90 days once an hour (one GSC call) and:
  - picks queries on the keyword's topic (a one-word topic needs that word, longer ones two
    thirds of their words), leaving out city/branch pages' queries (a page with ≥6 siblings
    under one path) unless the keyword is about that page; up to 8 preselected, editable;
  - warns when Google already shows one of our pages for the topic (≥20 impressions) and puts
    it first in the "update" list.
- Picked queries go into the prompt as «Як нас уже шукають у Google» (impressions · position):
  answer each where natural, not mandatory keys; ones already among the SEO keys are skipped.
- Everything happens while building the prompt, so it works the same in Claude chat mode.

## «Коротко про головне»: коротко, наша практика, заклик (2026-12-16)
Блок виходив громіздким (5 пунктів по 40+ слів). Тепер у промпті: 3–4 пункти, одне речення до 15 слів, увесь блок до 60 слів, без пояснень і номерів пунктів. Якщо є опис компанії, передостанній пункт — наша практика з 1 результатом із кейсів, останній — коли діяти зараз і що ми зробимо. Вступ бере інший результат, щоб не повторюватися. SEO-перевірка позначає блок понад 70 слів.

## Промпт: матеріали спершу, відповіді-кластери, унікальність (2026-12-16)
- Чат-промпт тепер іде в такому порядку: спершу матеріали (бриф, джерела, наша стаття), потім `<instructions>`, наприкінці завдання. Для Claude це найкращий порядок при довгих документах. На початку промпту є розділ «Матеріали», який пояснює кожен тег. Кожне `<source>` має дату `published` і кількість слів `words`.
- Правила унікальності: з джерел беремо факти, а не текст. Переказ речення за реченням теж вважається копією. Факти з кількох джерел зводимо в одне твердження. Кожен H2 має містити щось, чого немає в джерелах (інформаційний приріст).
- Розділ «Відповіді-кластери», замість одного рядка про AI-пошук: заголовок H2/H3 є питанням, перше речення під ним до 25 слів саме дає відповідь, далі деталі. Кожне речення з фактом самодостатнє, терміни однакові по всій статті, умовні ситуації оформлені як «Якщо… —», у тексті немає риторичних питань. FAQ ставить нові питання, і кожна відповідь починається з прямої відповіді.
- Перед виведенням Claude подумки проходить короткий чекліст. Нова SEO-перевірка: «перше речення розділу ≤ 30 слів».

## Обсяг статті — чітка вимога; перелінковка без додаткового списку (2026-12-16)
- Поле «Article length (words)» на сторінці Write тепер передається в промпт як вимога: ±10%, без мета-тегів. Якщо правила не вміщаються в обсяг, Claude скорочує деталі, підпитання й FAQ. Для статей до 1000 слів правила легші: 3–5 підпитань, 3 питання у FAQ, H3 лише там, де без них не обійтися.
- Прибрано список «Інші сторінки цієї ж практики» (`more_links`): туди потрапляли сторінки міст. Claude сам обирає, на які сторінки зі списку внутрішніх посилань і sitemap посилатися: на статті до 5 посилань, щонайменше 2, якщо є пов'язані.

## Key report, professional takeaways, mandatory comparison table (2026-12-18)
- After the article Claude prints `---` and «## Звіт по ключах»: a table of direct and diluted uses for the main and extra keys, with where each was used, plus a suggested sentence for any key it could not use word for word. The app cuts this report off before saving the draft and shows it once in an expander. The report is for the user and is not published.
- «Коротко про головне» uses the tone of a lawyer's written conclusion. The practice point is phrased in the third person («Адвокати «…» ведуть такі справи: …»), and the last point is a restrained business call to act. Labels like «Наш кейс:» and «зверніться до нас» are no longer used.
- The section on how our company helps is required in every article and includes a table comparing approaches: «Самостійно / Юрист без практики в таких справах / З адвокатом «…»». It compares approaches only: it never names or disparages other lawyers and gives no guarantees. The ethics rule now forbids naming or belittling others rather than forbidding any comparison.

## Images in every article (2026-12-18)
- The prompt asks for 2–3 images. The first is a header placed before the H1. The other 1–2 are an infographic or a topical scene placed in the section they explain.
- Each image is written as `![alt](translit-name.webp)`. The alt is 80–125 characters: the main key goes in the header's alt, and another image's alt gets one extra key. No dates, years, amounts or article numbers appear on the images, and there is no judge's gavel.
- The style is set in Settings → Writing («Our image style»). The default comes from the site's colours (#f5f7fa, #0f1623, #0a5cf5) and font (Manrope), since the blog has no published images yet.
- In chat Claude generates the images if it can (an infographic can be SVG). If it can't, it prints a «## Промпти для зображень» block after the article: file name, alt, size, and an English prompt for an image generator. The app cuts this block from the draft together with the key report and shows both once.
- `split_title` allows a header image before the H1. In the .docx an image line becomes an italic «[Зображення: файл · alt: …]» placeholder.

## H3 and H4 headings in the prompt (2026-12-22)
- H2 is a large subtopic, H3 a sub-question, stage or case inside it (sections over 200–250 words are split), H4 a specific situation or category inside an H3. No skipped levels and no headings for 1–2 sentences. Articles under 1000 words use H4 only when unavoidable.

## People first, few law references (2026-12-23)
- A section placed before the SEO rules says to write for a reader without legal training and that clarity beats keys and other rules. Law references: about 1 per 150 words, at most 2 per H2, in brackets at the end of a sentence, no «Норма» table column. An article number that is the topic itself (e.g. ст. 130) does not count.
- The older rules that asked for a norm next to every claim were rewritten, because they caused the overload. Facts are still checked against the law, but the reference is shown only when the reader needs it.

## SEO keys never get lost on the way to the prompt (2026-12-23)
- Bugs found: picking a saved keyword replaced text typed in the SEO keys field; Enter in that list added every match (354 in one test); the keyword's Russian version became a required key of the Ukrainian text; keys were reset by a page reload or an app restart.
- The Main keyword and SEO keys fields are now outside the form and keep their own text; the app only adds to it. The last used keys are stored in `search.write_keys`. Create uses a flag, because leaving the field reruns the page and used to swallow the click.
- `parse_keys` cleans pasted lists; `missing_keys` checks the finished prompt; the page warns when keys changed after the prompt was made and when there are more than one key per 100 words.
- `key_usage` counts exact and diluted uses per sentence and is shown after saving and in the SEO checklist. All extra keys must be used to pass (was 70%, and words scattered over the whole text counted).
- Exact matches are required (2026-12-23, user's decision): a key such as «оскарження 130 стаття» is a real query and must appear word for word at least once. A diluted form no longer replaces it, in the prompt or in the checklist.

## Answers instead of whole sources, only Ukraine (2026-12-25)
- Found on a real prompt: half of it was the Russian Wikipedia (mobilisation in the Russian Empire). Causes: the search had a 1500-word page minimum, which dropped about 45 good Ukrainian pages and left 6; the .ru block does not cover ru.wikipedia.org; the first 1000 words of each source were pasted whatever they said.
- Whole source texts no longer go into any prompt. `write/answers.py` cuts pages into passages of up to 55 words, compares them with the main key, SEO keys and Search Console queries (embeddings, words without them), and keeps the best answers without repeats: at most 4 per page and 700 words in total (`writer.answer_words`, replaces `max_words_per_source`). Questions, subtopics and terms are filtered the same way.
- `russian_page_reason` drops Russian sites, Russian editions (`ru.*`) and pages on Russian law; Wikipedia is in `rank.blocked_domains`. Both also apply to pages gathered earlier (Write page, content plan).
- Search queries ask questions («що робити», «строки», «судова практика», «які документи потрібні»); Russian ones always name Ukraine. A secondary key of 2+ words is its own query.
- The page length minimum is capped at 500 words (`MAX_MIN_WORDS`), also for old searches: it is not the length of our article.
- Pages in the article's language are ticked first, then by rank.
- The prompt starts with «відповідь на запитання, а не текст навколо ключа» (every sentence must answer the query), then «Сутності навколо ключів» and «Лише Україна».

## From questions to blocks (2026-12-25, the user's scheme)
- The prompt builds the plan as keyword → user's questions → information blocks → components. The type of answer picks the component: characteristics → table, rules → explanation and scheme, alternatives → comparison or catalogue, actions → steps, lists → bullets, risks → «помилка → наслідок → як уникнути». This replaces the older one-line rule about tables and lists.

## «Коротко про головне» = facts that answer real queries (2026-12-25)
- The first 3 points are ready facts, each answering a question people ask in Google or an LLM (brief questions, keys, Search Console, «Люди також питають»); general advice does not count. Then our practice and the call to act, as before. Limits grew to 18 words a point and 80 words in all (the check allows 90), so that facts fit next to those two points.

## Three WEBP images: hero + two (2026-12-26)
- Replaces the "2–3 images" rules of 2026-12-18. Every article gets exactly 3: a hero before the H1 and two in different sections (infographic or unique illustration, at least one infographic).
- Only WEBP. Claude makes the files in the chat when it can run code there; SVG or PNG is not accepted. Otherwise it prints prompts for an image generator and must not claim that it made files.
- Alt: the main key word for word in the hero, a different extra key word for word in each of the other two. A key in an alt doesn't replace the key in the text.
- The default style now describes the site's real covers (light blue or navy and gold, headline on the left, object on the right). Same style, but a new composition for every article. No logo: a redrawn one would be wrong, so the firm adds its own.

## Prompt: citable sentences, official links, practice figures, situations (2026-12-27)
- Rules with bad/good examples only. The figures of our cases are not collected into the prompt: the owner asked for requirements, and part of the cases isn't published, so they can't be checked against the site.
- Every fact sentence must make sense when quoted alone. 2–4 sections answer a concrete situation («[what happened]: [what to do]») and start with the answer. Search Console queries at positions 5–20 come first.
- Acts link to zakon.rada.gov.ua at the first mention, case numbers to the court register. An address Claude couldn't check is left out, not guessed.
- Practice figures must be real (cases, company text, client's notes). What is missing goes after the article into «## Дані від адвоката»: ready sentences with [N] for a lawyer to fill in. The app cuts this block from the draft like the key report. An unpublished case may be described without a link.
- SEO check: an article that names laws must link to an official source.

## Images are drawn in code, not generated (2026-12-27)
- With the old rules Claude used an image generator and returned stock-like photos of a desk. The prompt now forbids image generators and stock photos: a cover and two infographics are drawn as HTML/SVG, captured and saved as WEBP, then checked by eye.
- The default style is a layout spec taken from the site's own cover (1600×840) and infographic (1600×900), with the site's real logo paths, so the logo is included now and must not be redrawn. This replaces "no logo" and the ban on a gavel (the site's cover has one).
- When a chat can't run code, Claude gives the HTML of each image instead of a prompt for a generator.

## Prompt: better than the top pages, the firm mentioned throughout (2026-12-27)
- Claude compares the draft with the 2-3 strongest top pages point by point and improves the content, not the length. Competitors are never named.
- Besides the summary, intro, own section and call to action, the firm gets 2-4 one-sentence mentions in different sections (1-2 in short articles). Each names a concrete action on that section's problem and comes after the answer. This replaces "mention us twice more".
- Merits are shown through real case results, without self-praise or guarantees.

## H3 with keys, unique advice, report of examples (2026-12-27)
- 5-10 H3 per article (2-4 in short ones), at least half with an extra key, written only as `###`. The SEO check counts H3 and flags bold lines used as headings (FAQ questions excepted).
- The site itself shows `###` as a bold paragraph: the Markdown of an article had H3, its published page and all 8 blog pages checked had none. That has to be fixed on the site; the prompt can't help there.
- 3-5 pieces of advice on hidden obstacles (kinship to prove, unregistered marriage, wrong relative in the act). The examples show the way of thinking and must be checked for the article's own legal ground.
- After the key report Claude lists the headings and every piece of advice and example with its origin; the app cuts it from the draft with the rest of the report.

## Keys in H2-H4 and next to entities, length from the top, no padding (2026-12-27)
- Every extra key: 2-4 uses in different sections (1-2 exact, 1-2 diluted) when there are 120+ words per key, otherwise 1-2. Keys go into about half of H2 and H3, and diluted into H4. The SEO check counts both.
- A key stands in one sentence with an entity (authority, document, deadline, consequence), so the sentence can be quoted.
- The suggested length is the average of the first ten pages the search found, without stubs under 300 words and pages over twice the median. It was the median of the ticked sources + 10%. "Top" is the app's own ranking of found pages, not Google positions.
- The top's average says how much content readers expect. Claude may finish shorter when every question is answered. The old line "expand steps, examples and nuances if there is little material" invited padding and is gone.
- H3 count follows the length: 2-4 under 1000 words, 4-7 under 1800, 6-10 above. The fixed 5-10 gave a heading every 70 words in a 1200-word article.
- Vague or doubled rules removed or made countable; the template "SEO-стаття" no longer repeats and contradicts the key rules.
