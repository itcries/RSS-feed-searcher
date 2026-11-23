"""Markdown → HTML for publishing, and JSON-LD schema (Article, FAQPage, LegalService)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import markdown as md_lib

from contentfetch.core.write.seo_check import FAQ

_H = re.compile(r"^(#{1,6})\s+(.+)$")


def to_html(markdown_text: str, drop_h1: bool = True) -> str:
    """Article HTML; the H1 is dropped by default (the CMS shows the title itself)."""
    text = markdown_text.strip()
    if drop_h1 and text.startswith("# "):
        text = text.split("\n", 1)[1] if "\n" in text else ""
    return md_lib.markdown(text, extensions=["tables", "sane_lists"], output_format="html")


def _plain(s: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return re.sub(r"[*_`>#]", "", s).strip()


def faq_pairs(markdown_text: str) -> list[tuple[str, str]]:
    """(question, answer) from the FAQ section: H3 questions or bold questions + paragraphs."""
    lines = markdown_text.splitlines()
    start = None
    for i, line in enumerate(lines):
        m = _H.match(line)
        if m and any(t in m.group(2).lower() for t in FAQ):
            start, level = i + 1, len(m.group(1))
            break
    if start is None:
        return []
    pairs: list[tuple[str, str]] = []
    q, answer = "", []  # type: ignore[var-annotated]
    for line in lines[start:]:
        m = _H.match(line)
        if m and len(m.group(1)) <= level:
            break
        qm = re.match(r"^\s*(?:#{3,6}\s+|\*\*|\d+\.\s+\*\*)(.+?\?)\**\s*$", line)
        if qm:
            if q and answer:
                pairs.append((q, " ".join(answer)))
            q, answer = _plain(qm.group(1)), []
        elif q and line.strip():
            answer.append(_plain(line))
    if q and answer:
        pairs.append((q, " ".join(answer)))
    return pairs


def company_name(about: str) -> str:
    m = re.search(r"«([^»]+)»", about)
    return m.group(1) if m else ""


def json_ld(
    *,
    title: str,
    description: str,
    markdown_text: str,
    language: str,
    url: str = "",
    site_url: str = "",
    about: str = "",
    author: str = "",
    published: datetime | None = None,
) -> list[dict[str, Any]]:
    org_name = company_name(about)
    org: dict[str, Any] = {"@type": "LegalService", "name": org_name or site_url, "url": site_url}
    if about:
        org["description"] = about.split("\n")[0][:300]
    article: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": title[:110],
        "description": description,
        "inLanguage": language,
        "publisher": {"@type": "Organization", "name": org_name or site_url, "url": site_url},
    }
    if url:
        article["mainEntityOfPage"] = url
    if author:
        article["author"] = {"@type": "Person", "name": author.split(",")[0].strip()}
    elif org_name:
        article["author"] = {"@type": "Organization", "name": org_name}
    if published:
        article["datePublished"] = published.date().isoformat()
        article["dateModified"] = published.date().isoformat()
    out: list[dict[str, Any]] = [article]
    pairs = faq_pairs(markdown_text)
    if pairs:
        out.append(
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": q,
                        "acceptedAnswer": {"@type": "Answer", "text": a},
                    }
                    for q, a in pairs
                ],
            }
        )
    if org_name or site_url:
        out.append({"@context": "https://schema.org", **org})
    return out


def json_ld_script(items: list[dict[str, Any]]) -> str:
    return "\n".join(
        '<script type="application/ld+json">'
        + json.dumps(item, ensure_ascii=False).replace("</", "<\\/")
        + "</script>"
        for item in items
    )
