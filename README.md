# ContentFetch

A local web app for macOS that finds articles for your keywords, extracts the clean main text (no menus, ads, cookie banners or comments), ranks them, and saves them as organised files with their metadata and source URL.

Everything runs on your Mac. Search goes through your own SearXNG instance in Docker; ranking uses a small local embedding model. There is no AI rewriting: articles are saved exactly as extracted.

- **Find:** rule-based query variants → SearXNG (or Brave / Tavily / SerpAPI with your key)
- **Extract:** trafilatura, with readability as fallback; title, author, dates, site, language, headings, links, main image
- **Filter:** robots.txt, paywalls/CAPTCHAs (skipped, never bypassed), listing pages, too-short pages, wrong language, duplicates. Every skipped page gets a recorded reason.
- **Rank:** 0–100 score from keyword match (BM25), meaning (multilingual embeddings), title/headings, freshness, depth and metadata
- **Save:** Markdown with YAML front matter, JSON, clean HTML, TXT, DOCX, and merged files with a table of contents, plus `index.csv`, `skipped.csv` and `search_report.md`
- **Browse:** library with full-text search, re-export, ZIP download, batch mode for many keywords

Works with English and Ukrainian out of the box (more languages: Settings → Languages).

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

1. **New Search:** enter a primary keyword (and optional secondary keywords), language, how many articles to save, date range, minimum length, domain filters, formats and output folder, then press **Start**. Progress updates live; you can pause, resume or cancel.
2. **Results:** when ranking is done, review the table (click headers to sort, filter by score/site/language). The top N are pre-ticked; tick or untick **Save**, preview any article next to its metadata and score breakdown, then press **Save selected**. The **Skipped** tab lists every rejected page with its reason. **Re-run steps** can re-rank, re-extract or search again.
   With **Auto-save** ticked on New Search, the top N are saved without review.
3. **Library:** search inside every saved article (all words must match; `"quotes"` for a phrase), filter by keyword, site, language and publish date, then open the file, reveal it in Finder, read it inline or open the original.
4. **Export:** write a search's saved articles again in other formats, regenerate the index files, or download the folder as a ZIP.
5. **Batch Mode:** upload a TXT (one search per line: `keyword | secondary, secondary`) or CSV (`primary` column, optional `secondary`, `language`, `region`, `max_articles`, `date_filter`, `min_words`, `include_domains`, `blocked_domains`). Searches run one after another in the background; pause/resume all, retry failed ones, cancel the rest. Jobs continue if you close the browser and resume after a restart.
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

Cyrillic titles are transliterated with the official Ukrainian system (`Як заварити каву` → `001_yak-zavaryty-kavu.md`). Set `save.transliterate_filenames: false` to keep Cyrillic names.

---

## Configuration

`config.yaml` holds the behaviour and is edited by the Settings page; `.env` holds the API keys only. Both are validated on load; a typo gives a clear error.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `search` | `provider` | `searxng` | `searxng`, `brave`, `tavily`, `serpapi` (API ones need a key) |
| | `searxng_url` | `http://localhost:8888` | |
| | `results_per_query` / `max_pages_per_query` | 20 / 2 | results requested per query |
| | `max_queries` | 8 | query variants per search |
| | `candidate_multiplier` | 4 | fetch at most N × "articles to save" pages |
| | `non_article_domains` | YouTube, TikTok, … | skipped as "video/social media page" |
| `defaults` | `language`, `region`, `max_articles`, `date_filter`, `min_words`, `formats`, `output_dir`, `auto_save` | en, –, 20, any, 300, md+json, `~/ContentFetch/output`, false | New Search form defaults |
| `languages` | | `en`, `uk` | languages offered in the UI |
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
| `rank` | `use_embeddings`, `embedding_model` | true, `paraphrase-multilingual-MiniLM-L12-v2` | |
| | `weights` | bm25 25, semantic 30, title_headings 15, freshness 10, depth 12, metadata 8 | relative weights |
| | `trusted_domains` | `{}` | `{domain: bonus points}` added to the score |
| | `blocked_domains` | `[]` | excluded from every search |
| `save` | `on_conflict` | `suffix` | `suffix` or `skip`; never overwrite |
| | `transliterate_filenames`, `max_filename_length` | true, 80 | |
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
  app/              Streamlit pages (main.py = entry) + shared widgets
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
