"""index.csv / index.json, skipped.csv and search_report.md for a search folder."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

INDEX_COLUMNS = [
    "number",
    "title",
    "url",
    "site",
    "author",
    "published",
    "updated",
    "language",
    "word_count",
    "relevance_score",
    "keywords_matched",
    "files",
]


def write_index(folder: Path, rows: list[dict[str, Any]]) -> None:
    """``rows`` use INDEX_COLUMNS keys; ``files`` and ``keywords_matched`` are lists."""
    rows = sorted(rows, key=lambda r: r["number"])
    # utf-8-sig so Excel/Numbers on macOS open Cyrillic correctly.
    with (folder / "index.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=INDEX_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(
                {
                    **r,
                    "keywords_matched": "; ".join(r["keywords_matched"]),
                    "files": "; ".join(r["files"]),
                }
            )
    (folder / "index.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )


def write_skipped(folder: Path, rows: list[dict[str, Any]]) -> None:
    """``rows``: url, stage, reason, title."""
    with (folder / "skipped.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["url", "stage", "reason", "title"])
        w.writeheader()
        w.writerows(rows)


def render_report(
    *,
    search: dict[str, Any],
    counts: dict[str, int],
    stats: dict[str, Any],
    skipped: list[dict[str, Any]],
    saved: list[dict[str, Any]],
) -> str:
    now = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    sec = search.get("secondary_keywords") or []
    lines = [
        f"# Search report: {search['primary_keyword']}",
        "",
        f"- **Generated:** {now}",
        f"- **Search started:** {search['created_at']}",
        f"- **Primary keyword:** {search['primary_keyword']}",
        f"- **Secondary keywords:** {', '.join(sec) if sec else '-'}",
        f"- **Languages / region:** {', '.join(search.get('languages') or [search['language']])}"
        f" / {search.get('region') or 'any'}",
        f"- **Keyword in other languages:** "
        f"{', '.join(f'{k}: {v}' for k, v in (search.get('keyword_variants') or {}).items()) or '-'}",
        f"- **Ukrainian sites only:** {'yes' if search.get('ukrainian_only') else 'no'}",
        f"- **Your own queries:** {'; '.join(search.get('custom_queries') or []) or '-'}"
        + (" (only these)" if search.get("only_custom_queries") else ""),
        f"- **Provider:** {stats.get('provider', search.get('provider'))}",
        f"- **Date filter:** {search['date_filter']}",
        f"- **Min words:** {search['min_words']}",
        f"- **Articles requested:** {search['max_articles']}",
        f"- **Include-only domains:** {', '.join(search.get('include_domains') or []) or '-'}",
        f"- **Blocked domains:** {', '.join(search.get('blocked_domains') or []) or '-'}",
        f"- **Formats:** {', '.join(search.get('formats') or [])}",
        f"- **Semantic ranking:** {'on' if stats.get('semantic_ranking') else 'off (BM25 only)'}",
        "",
        "## Queries",
        "",
        *[f"{i}. `{q}`" for i, q in enumerate(search.get("queries") or [], 1)],
        "",
        "## Counts",
        "",
        "| Stage | Count |",
        "|---|---|",
        f"| Raw search results | {stats.get('raw_results', 0)} |",
        f"| Duplicate URLs merged | {stats.get('duplicate_urls_merged', 0)} |",
        f"| Unique URLs found | {counts['found']} |",
        f"| Fetched | {counts['fetched']} |",
        f"| Extracted articles | {counts['extracted']} |",
        f"| Skipped | {counts['skipped']} |",
        f"| Saved | {counts['saved']} |",
        "",
    ]
    if skipped:
        by_reason = Counter(_reason_group(r["reason"]) for r in skipped)
        lines += ["## Skip reasons", "", "| Reason | Pages |", "|---|---|"]
        lines += [f"| {r} | {n} |" for r, n in by_reason.most_common()]
        lines += ["", "Full list: `skipped.csv`.", ""]
    errors = stats.get("search_errors") or []
    if errors:
        lines += ["## Search errors", "", *[f"- {e}" for e in errors], ""]
    if saved:
        lines += ["## Saved articles", "", "| # | Score | Title | Site |", "|---|---|---|---|"]
        for r in sorted(saved, key=lambda r: r["number"]):
            title = str(r["title"]).replace("|", "\\|")
            lines.append(
                f"| {r['number']} | {round(r['relevance_score'])} | [{title}]({r['url']}) | {r['site']} |"
            )
        lines.append("")
    return "\n".join(lines)


def _reason_group(reason: str) -> str:
    """Collapse numbers so '(212 words < 300)' and '(98 words < 300)' group together."""
    import re

    return re.sub(r"\(.*\)$", "", reason).strip() or reason
