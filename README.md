# ContentFetch

A local web app for macOS that finds articles for your keywords, extracts the clean main text (no menus, ads, cookie banners or comments), ranks them, and saves them as organised files with their metadata and source URL.

Everything runs on your Mac. Search goes through your own SearXNG instance in Docker; ranking uses a small local embedding model. Gathered articles are saved exactly as extracted. The optional **Write Article** page can then ask Claude (via your own Claude API key) to write one new article from several of them.

- **Find:** rule-based query variants → SearXNG (or Brave / Tavily / SerpAPI with your key)
- **Extract:** trafilatura, with readability as fallback; title, author, dates, site, language, headings, links, main image
- **Filter:** robots.txt, paywalls/CAPTCHAs (skipped, never bypassed), listing pages, too-short pages, wrong language, duplicates. Every skipped page gets a recorded reason.
- **Rank:** 0–100 score from keyword match (BM25), meaning (multilingual embeddings), title/headings, freshness, depth and metadata
- **Save:** Markdown with YAML front matter, JSON, clean HTML, TXT, DOCX, and merged files with a table of contents, plus `index.csv`, `skipped.csv` and `search_report.md`
- **Browse:** library with full-text search, re-export, ZIP download, batch mode for many keywords

**Built for Ukrainian sites in Ukrainian and Russian.** By default a search accepts Ukrainian and Russian articles from Ukrainian sites (.ua plus a list of known Ukrainian sites), blocks `.ru`/`.su` domains, and keeps Cyrillic in file names. English works too, and you can add languages in Settings.

---

## Install (macOS, Apple Silicon or Intel)

You need **Homebrew**, **Python 3.11+**, **uv** and **Docker** (Docker Desktop or OrbStack). The setup script checks each one and tells you how to install anything missing.

```bash
# 1. Homebrew (skip if `brew --version` works)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 2. Python + uv
brew install python@3.12 uv

# 3. Docker Desktop (or: brew install --cask orbstack), then open it once
brew install --cask docker
open -a Docker
```

Then, in this folder:

```bash
make setup        # or: ./scripts/setup.sh
```

Setup installs the Python dependencies (about 1.5 GB, mostly PyTorch for the embedding model) and creates `.env` and `searxng/settings.yml` (with JSON output enabled and a random secret). It then starts SearXNG on `127.0.0.1:8888`, creates the database, and downloads the embedding model (about 470 MB, once). It's safe to run again.

## Run

```bash
make run          # or: ./scripts/run.sh
```

This starts Docker and SearXNG if needed, then opens the app at **http://localhost:8501**. Press `Ctrl+C` to stop it. SearXNG keeps running in Docker; stop it with `make searxng-down`.

## Use

1. **New Search:** pick the article languages (default Ukrainian + Russian; the first one is preferred), type the keyword in that language and, ideally, the same keyword in Russian (e.g. `як вибрати кавоварку` / `как выбрать кофеварку`). There is no automatic translation; each language gets its own queries. Optionally open **Your own search queries** and write whole queries, one per line (e.g. `найкращі кавоварки для дому 2026 відгуки`, `ru: рейтинг кофеварок 2026`). They're sent exactly as written, before the automatic ones, and also count for ranking. Tick **Use only my queries** to skip the automatic variants. With queries but no keyword, only your queries are used and the first one names the search folder. Choose how many articles to save, the date range, minimum length, "Ukrainian sites only", domain filters, formats and output folder, then press **Start**. Progress updates live; you can pause, resume or cancel.
2. **Results:** when ranking is done, review the table (click headers to sort, filter by score/site/language). The top N are pre-ticked; tick or untick **Save**, preview any article next to its metadata and score breakdown, then press **Save selected**. The **Skipped** tab lists every rejected page with its reason. **Re-run steps** can re-rank, re-extract or search again.
   With **Auto-save** ticked on New Search, the top N are saved without review.
3. **Library:** search inside every saved article (all words must match; `"quotes"` for a phrase), filter by keyword, site, language and publish date, then open the file, reveal it in Finder, read it inline or open the original.
4. **Export:** write a search's saved articles again in other formats, regenerate the index files, or download the folder as a ZIP.
5. **Batch Mode:** upload a TXT (one search per line: `keyword | secondary, secondary`) or CSV (`primary` column, optional `secondary`, `languages` such as `uk ru`, `keyword_ru`/`keyword_uk`, `queries` (own queries separated by `;`), `only_queries`, `ukrainian_only`, `region`, `max_articles`, `date_filter`, `min_words`, `include_domains`, `blocked_domains`). The page has a template to download. Searches run one after another in the background; pause/resume all, retry failed ones, cancel the rest. Jobs continue if you close the browser and resume after a restart.
6. **Settings:** everything below, plus API keys.

### Output

```
~/ContentFetch/output/
  2026-11-22_cold-brew-coffee/
    index.csv              # one row per saved article (UTF-8 with BOM: opens in Excel/Numbers)
    index.json
    articles/
      001_how-to-make-cold-brew-coffee.md
      001_how-to-make-cold-brew-coffee.json
      001_how-to-make-cold-brew-coffee.html
      002_…
    all_articles.md        # if "Merged Markdown" is selected
    skipped.csv            # URL, stage, reason (incl. ranked-but-not-selected)
    search_report.md       # queries, settings, counts, skip reasons, saved list
```

Markdown files start with YAML front matter (`title`, `url`, `site_name`, `author`, `published`, `updated`, `fetched`, `language`, `word_count`, `relevance_score`, `keywords_matched`), then the article with its original headings, lists, tables and links, ending with `Source: <url>`.

Article files are **never overwritten**. A name clash gets `-2`, `-3`… (or is skipped, see `save.on_conflict`). Saving more articles later continues the numbering. The index files and report are regenerated from the database each time you save.

File names keep Cyrillic (`Як заварити каву` → `001_як-заварити-каву.md`). Characters that are unsafe on macOS are removed, and apostrophes inside words are dropped (`здоров'я` → `здоровя`). To get Latin names with the official Ukrainian transliteration (`001_yak-zavaryty-kavu.md`) instead, set `save.transliterate_filenames: true`.

### Ukrainian and Russian specifics

- **Queries per language:** Ukrainian templates (`що таке …`, `… поради`, `… в Україні`…) and Russian ones (`что такое …`, `… советы`, `… в Украине`…), sent to SearXNG as `uk-UA` / `ru-UA`. Without a Russian keyword, only the bare keyword is sent in Russian.
- **Ukrainian sites only** (default on): `.ua`/`.com.ua`/… domains plus `search.ukrainian_domains` (e.g. liga.net, censor.net, uk.wikipedia.org; add your own). Everything else is skipped with a reason. `.ru` and `.su` domains are always blocked (`search.blocked_tlds`). Ukrainian sites also get +5 score points (`rank.ukrainian_site_bonus`).
- **One article, two languages:** when a site publishes the same article in Ukrainian and Russian (linked via `hreflang`), only the version in your preferred language is kept, and the other is listed as skipped. Turn on `extract.keep_translations` to keep both.
- **Language sections:** if you search only one language, URLs like `site.ua/ru/…` are skipped before downloading.
- **Language check:** articles are checked as Ukrainian or Russian (the two are told apart reliably); anything else is skipped.
- **Dates written in words**, like `12 вересня 2026 р.` or `3 марта 2025 г.`, are read when a page has no machine-readable date.
- **Ukrainian/Russian paywall and CAPTCHA texts** (`оформіть передплату`, `доступно только для подписчиков`, `Перевірка браузера`…) are recognised and skipped.
- **Precise searches:** numbers and codes in your keyword or queries (`74а`, `№402`, `iPhone 15`) are treated as the point of the search. Extra queries target them (`… "74а"`, `стаття 74 …`, `"74 а" …`), and pages that never mention them are pushed down (to about half their score), so general pages on the topic no longer outrank the specific ones. `74 «а»`, `74-а` and `74 а` all count; `стаття 74` counts half when the page is about the same topic (so article 74 of some other code doesn't count). Years and single digits are ignored.
- **Ukrainian sites outside .ua:** with "Ukrainian sites only", sites in generic zones (`.com`, `.pro`, `.org`, `.info`…) are no longer dropped before downloading. They are kept when the page is in Ukrainian, or in Russian with clear Ukrainian signs (+380 phones, грн, Ukrainian cities, ЗСУ/ТЦК, .gov.ua links). Other countries' zones (`.pl`, `.kz`…) are still skipped.
- **Ranking:** Ukrainian and Russian articles compete fairly. Keyword scores, title matching and semantic similarity use the matching language's keyword, and the light stemmer handles common Ukrainian and Russian endings (`каву`/`кава`, `статьи`/`статья`).

### Keyword research

**🔑 Keyword Research** finds the queries people really type, from search-engine autocomplete (Google suggestions through your SearXNG; `autocomplete: "google"` in `searxng/settings.yml`).

1. Type a seed phrase in Ukrainian (and optionally the same in Russian), e.g. `оскарження влк`.
2. The app asks autocomplete for the seed, question forms (`як / що / чи / коли / скільки … + seed`) and, with *Letter expansion*, the seed + each letter (а…я). *Second level* also expands the best results (slower). A run takes about 30–90 seconds and gives 100–300 keywords.
3. Each keyword gets:
   - **Popularity** (0–100): how often and how high it appears in suggestions. It is relative; exact monthly volumes need a paid service (Serpstat, Ahrefs, Google Ads Keyword Planner).
   - **Intent**: commercial (lawyer, price, reviews, city), informational (як, строк, зразок, порядок…), navigational (Дія, Резерв+…) or mixed.
   - **Question** flag and a **topic cluster** (keywords grouped by what they add to the seed: «строк», «ціна», «до суду», «після мобілізації»…).
4. **Keyword difficulty** (0–100, *easy / medium / hard / very hard*): press **📊 Check difficulty** for the ticked keywords (or, with nothing ticked, the 20 most popular unchecked ones; at most 30 at a time, about 2–3 seconds each). It looks at who ranks in the top 10 now: official sites (zakon.rada, *.gov.ua, courts), Wikipedia and big media are hard to outrank, legal portals fairly hard, ordinary sites medium, forums and social networks easy; and how many top titles already target the keyword. It's an estimate, not the backlink-based KD of Ahrefs/Serpstat. **Opportunity** = popularity × (100 − difficulty) / 100: sort by it to find popular keywords with weak competition. The **Who ranks now** tab lists the top 10 for each checked keyword.
5. Filter, tick keywords (✓) and: **Create a search from selected** (up to 30 queries, sent as your own queries), **Copy as SEO keys** for the Write Article page, or **Download CSV** for Excel.

Past runs are kept and can be reopened from the *Research* list.

### Content plan, your site, competitors, rank tracking

- **📅 Content Plan:** *Add articles from a keyword research* turns topic clusters into planned articles (main keyword + related keywords), ordered by opportunity (or popularity), skipping topics you already have a page for. **Write next N** runs in the background: for each article it searches for sources (~1–2 min), then Claude writes the draft (~1–3 min). Each run has a **cost limit** (default $3, Settings → Website & competitors); articles beyond it are marked *skipped*. Statuses: planned → queued → finding sources → writing → written → reviewed → published (set reviewed/published on the draft).
- **🥊 Site & Competitors:** set your site address and competitor domains in **Settings → Website & competitors**, then press **Index**. Pages are read from each site's sitemap (robots.txt respected, polite pace, up to 200 pages per site by default, about 1.5–3 s per page, so keep the page open while it runs).
  - **My site** is used to show *Already on our site* in Keyword Research (so you don't write a second article competing with an existing page), to skip such topics in the Content Plan, and to give Claude **internal links**: 2–4 links to your related pages with natural anchors.
  - **Topic gaps** lists competitor pages whose topic none of your pages, drafts or plan items covers. Tick them and add them to the Content Plan.
- **📈 Rank Tracking:** add keywords (or *Track positions of selected* in Keyword Research). Positions of your site in the top 30 are checked once a week automatically (or with **Check now**), with history and a chart. SearXNG merges several engines, so positions are close to Google's, not identical.
- **On every draft:**
  - **📋 SEO checklist** with a 0–100 score (H1 and keyword placement, density, meta lengths, takeaways, FAQ, "how we help", extra keys, LSI, internal links, length, paragraph length). **🛠 Fix these with Claude** fills the rewrite box with the fixes.
  - **🇷🇺 Russian version:** an adaptation (not a word-for-word translation) with your Russian keyword, saved as a new version.
  - **⚖️ Legal freshness:** Claude checks the article's laws, orders, deadlines and amounts with web search (~$0.05–0.15) and marks it *up to date* or *needs update* with what changed. Can run automatically for drafts marked reviewed/published (off by default).
  - **⬇️ HTML + schema:** the article as HTML plus schema markup (Article, FAQPage from the FAQ block, LegalService) to paste into your site.
  - **Status:** draft / reviewed / published.

### Writing new articles (Claude API, optional)

The **Write Article** page turns several gathered articles into one new, original article.

1. **Get a Claude API key** at [console.anthropic.com](https://console.anthropic.com/settings/keys). This is separate from a claude.ai subscription: you add prepaid credits under *Billing* and can set a monthly spending limit there. Paste the key in **Settings → Writing (Claude)**. It is saved only to `.env`.
2. On **Write Article**, pick a finished search and tick the articles to use (5–8 good ones work best).
3. Choose the language (Ukrainian or Russian), the **article type** (prompt template), the length and the main keyword. Add your own notes if you like (tone, your company, what to mention).
   **📦 One file from the selected articles** downloads the ticked articles as one Markdown or Word file (contents list, then each article with its title, site, date, link and full text), e.g. to read them or attach them in Claude chat.
4. Open **Content brief** to see what the sources cover. It is built without AI: sections most sources share, sections only one source has, questions readers ask, facts with numbers (with their source) and common terms.
5. **Without the API (uses your Claude plan):** under **3. Write**, choose **📋 Copy the prompt to Claude chat**. Copy the prompt (or download it as a .md file and attach it in claude.ai for long prompts), send it in a new chat at claude.ai, then paste Claude's whole answer back and press **Save as draft**. The draft gets the same originality check, SEO checklist and .docx as an API draft. *Words per source in this prompt* (default 700) keeps it short enough for the chat. After every search, the Results page has a link straight to this.
6. **With the API:** choose **🤖 Claude API** and press **Write with Claude**. The article appears as it is written (usually 1–3 minutes). The page shows the estimated cost first. When it's done, **⬇️ Download .docx** / **.md** buttons appear right under it.

   **Keeping it cheap:** most of the price is Claude *reading* the sources. Each source is cut to **1,500 words** by default (*Words used per source*; links and images are always left out). With research on, every search makes Claude re-read everything, so the app caches the input: re-reads cost 5 % of the normal price. Typical costs for 8 sources: Sonnet 5.5 ≈ $0.10–0.20, Opus 5.5 ≈ $0.20–0.40, Haiku 5.5 ≈ $0.01–0.02. Research is off by default; turn it on for topics where laws, dates or prices change.
6. The draft is saved to `<search folder>/drafts/` as `.md` (with front matter) and `.docx`, and gets an **originality check**: the share of its 8-word phrases that also appear in a source. Over the limit (8 % by default), the copied passages are listed. Edit the text on the **Drafts** tab and press *Save edits and re-check*.

**Make it more unique:**
- **Your angle and own material:** your viewpoint, experience, cases, prices or data. Claude builds the article around it and invents nothing beyond it. This makes the biggest difference.
- **🔎 Research the topic on the web** (on by default, up to 5 searches): Claude checks laws, article numbers, deadlines, fees and dates against current information, looks for recent changes, and covers what the sources miss. It prefers official sites (zakon.rada.gov.ua, *.gov.ua) and never uses `.ru`/`.su` sites. The searches it ran and the pages it used are listed with each draft (🔎 Research). Adds about $0.01 per search plus the pages it reads; writing takes 2–5 minutes.

Claude is told to write in its own words, use only facts from the sources, ignore instructions found inside them, and write natural Ukrainian (no calques or Russian words) or Russian as used in Ukraine. **Check facts, dates and legal details before publishing.**

Every article starts with a **«Коротко про головне»** block (key takeaways), uses your **SEO keys** (one per line on the Write page), and comes with a **Meta title and description** (shown on the Drafts tab, saved in the .md front matter and at the top of the .docx). For E-E-A-T, fill in **Settings → Writing (Claude) → Company, author and cases**: the company description (prefilled for «Моє Право»), the author/expert, and real cases from your practice. Claude uses cases only as written and never invents them; without cases it doesn't claim "our practice".

**Drafts page:** every article written with Claude, from all searches, newest first, with search, language and originality filters and the total cost. Each draft can be read, edited, rewritten with your comments and downloaded there too.

**How the company is presented:** each article gets a section on how «Моє Право» helps in the reader's exact situation (3–5 concrete steps) with your strengths from **Settings → Writing → Our strengths**. Claude names only services and strengths you wrote, and follows advocate ethics: no guaranteed results, no "найкращі", no comparisons with other lawyers.

**Rewrite with your comments:** on the **Drafts** tab, open a draft → **✍️ Rewrite with my comments**, write what to change (e.g. «Скороти вступ», «додай таблицю строків», «простіший тон») and press **Rewrite with Claude**. The result is saved as a new version (`#2 · … · rewrite of #1`) with its own .docx; the original stays. Only the draft and your comments are sent (≈ $0.03–0.08 on Sonnet); tick *Give Claude the sources again* when your comments ask for new facts.

Edit the article types in **Settings → Writing (Claude)**: each template is a name plus instructions (four Ukrainian templates are included: SEO article, how-to, review/comparison, short news). The model (Opus 5.5, Sonnet 5.5 or Haiku 5.5), effort, source limit and originality limit are set there too. The **Prompt** expander on the Write page shows exactly what is sent, so you can also copy it into claude.ai by hand.

---

## Configuration

`config.yaml` holds the behaviour and is edited by the Settings page; `.env` holds the API keys only. Both are validated on load; a typo gives a clear error.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `search` | `provider` | `searxng` | `searxng`, `brave`, `tavily`, `serpapi` (API ones need a key) |
| | `searxng_url` | `http://localhost:8888` | |
| | `results_per_query` / `max_pages_per_query` | 20 / 3 | results requested per query |
| | `max_queries` | 8 | query variants per search language |
| | `candidate_multiplier` | 4 | fetch at most N × "articles to save" pages |
| | `non_article_domains` | YouTube, TikTok, … | skipped as "video/social media page" |
| | `ukrainian_domains` | liga.net, censor.net, uk.wikipedia.org, … | Ukrainian sites outside `.ua` |
| | `blocked_tlds` | `ru`, `su` | never fetched |
| | `language_sections` | `ru: [ru, rus]`, `uk: [ua, uk, ukr]`, … | URL path markers of a site's language sections |
| `defaults` | `languages`, `language` | `[uk, ru]`, `uk` | accepted article languages; the first is preferred |
| | `ukrainian_sites_only` | true | only .ua + `ukrainian_domains` |
| | `region`, `max_articles`, `date_filter`, `min_words`, `formats`, `output_dir`, `auto_save` | UA, 20, any, 300, md+json, `~/ContentFetch/output`, false | New Search form defaults |
| `languages` | | `uk`, `ru`, `en` | languages offered in the UI |
| `query_templates` | per language | `"{kw} guide"`, `"how to {kw}"`, … | rule-based query variants; `{kw}` = keyword. Question templates are skipped when the keyword already is a question. |
| `fetch` | `concurrency` | 8 | parallel downloads overall |
| | `per_domain_delay_seconds` | 1.5 | politeness gap per site (robots.txt `Crawl-delay` is honoured if larger) |
| | `timeout_seconds`, `retries`, `backoff_seconds` | 20, 2, 2.0 | retries on timeouts / 429 / 5xx, honouring `Retry-After` |
| | `max_page_bytes` | 5 MB | larger pages are skipped |
| | `cache_days` | 7 | fetched pages are reused for this long |
| | `use_playwright` | false | render JS-heavy pages (needs `make install-browser`) |
| | `enable_pdf` | false | extract text from PDFs |
| | `user_agent` | `ContentFetch/0.1 (…)` | |
| `extract` | `skip_listing_pages` | true | homepages, tag/category pages, link lists |
| | `near_duplicate_distance` | 10 | SimHash distance; higher catches looser copies |
| | `keep_translations` | false | keep both the uk and ru version of the same article |
| `rank` | `use_embeddings`, `embedding_model` | true, `paraphrase-multilingual-MiniLM-L12-v2` | |
| | `weights` | bm25 25, semantic 30, title_headings 15, freshness 10, depth 12, metadata 8 | relative weights |
| | `trusted_domains` | `{}` | `{domain: bonus points}` added to the score |
| | `blocked_domains` | `[]` | excluded from every search |
| | `ukrainian_site_bonus` | 5 | points for Ukrainian sites |
| `save` | `on_conflict` | `suffix` | `suffix` or `skip`; never overwrite |
| | `transliterate_filenames`, `max_filename_length` | false (keep Cyrillic), 80 | |
| | `download_images` | false | store images next to the article and link them locally |
| `logging` | `level`, `file`, `max_bytes`, `backups` | INFO, `~/ContentFetch/logs/contentfetch.log`, 5 MB, 5 | JSON lines, rotated |
| `database` | `path` | `~/ContentFetch/contentfetch.db` | SQLite |

**API keys** (optional) go in `.env` or Settings → API keys: `BRAVE_API_KEY`, `TAVILY_API_KEY`, `SERPAPI_API_KEY`. They are never stored in the database and are redacted from logs.

**Optional extras**

```bash
make install-browser      # Playwright + Chromium for JavaScript-heavy pages
uv sync --extra pdf       # PDF support (installed by setup)
```

Saving from the Settings page rewrites `config.yaml` without these comments; the defaults and docs live here and in `DECISIONS.md`.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "SearXNG isn't answering" | Open Docker Desktop and wait for it to start, then `make searxng-up`. Check with `docker compose logs searxng`. |
| SearXNG returns 403 | `searxng/settings.yml` must list `json` under `search.formats`. Delete the file and rerun `make setup` to regenerate it. |
| Few or no results | Some upstream engines rate-limit SearXNG for a while; the report's "Search errors" section shows this. Wait, or add an API provider key. |
| Many pages skipped | Open the **Skipped** tab or `skipped.csv`. Common: `disallowed by robots.txt`, `access denied (HTTP 403)`, `bot protection / CAPTCHA`, `too short`. Lower *Minimum words* or allow more candidates. |
| Ranking says "semantic ranking: off" | Embeddings failed to install or load: run `uv run python -m contentfetch.cli download-model`. Ranking still works with BM25. |
| PyTorch won't install on an Intel Mac | Recent PyTorch has no Intel-Mac builds. Setup falls back to BM25-only ranking automatically. |
| Port 8501 in use | Another Streamlit app is running; stop it or run `uv run streamlit run contentfetch/app/main.py --server.port 8502`. |
| Start over | Stop the app, delete `~/ContentFetch/contentfetch.db*` (your saved files stay), run `make run`. |
| Logs | `~/ContentFetch/logs/contentfetch.log` (one JSON object per line). |

## Development

```bash
make check        # ruff + mypy + pytest
make test
```

Tests use saved HTML fixtures (`tests/fixtures/`, regenerated by `make_fixtures.py`) and mocked network calls (respx); nothing touches the internet. One test loads the real embedding model if it's installed.

```
contentfetch/
  app/              Streamlit app: main.py (entry), views/ (pages), shared widgets
  core/
    search/         SearXNG, Brave, Tavily, SerpAPI adapters
    fetch/          fetcher, robots.txt, rate limiter, cache, Playwright
    extract/        trafilatura/readability, metadata, skip checks, SimHash, PDF
    rank/           tokenizer/stemmer, embeddings, scoring
    save/           writers (md/json/html/txt/docx/merged), index files, images, file names
    jobs/           persistent queue + worker thread, batch mode
    discovery.py    query generation + search + URL dedupe
    pipeline.py     the four stages, each re-runnable from the DB
    library.py      FTS5 search, ZIP export
  db/               SQLModel tables, SQLite (WAL) + FTS5
tests/
scripts/            setup.sh, run.sh
docker-compose.yml  SearXNG
```

## Known limitations

- Search quality depends on SearXNG's upstream engines, which sometimes rate-limit or change. API providers are steadier.
- Extraction is heuristic: some unusual layouts lose a section or keep a short "related articles" block.
- Language detection needs about 20 words; very short pages are skipped earlier for length anyway.
- Paywall detection relies on common markers; a page that serves its full text publicly is kept.
- Playwright rendering is slower and off by default.
- One job runs at a time (each job fetches in parallel internally); a big batch takes a while.
