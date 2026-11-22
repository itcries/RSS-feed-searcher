"""Publish dates written as text in Ukrainian or Russian ("12 вересня 2026", "3 марта 2025 г.").

Used only when the page has no machine-readable date (meta tags, JSON-LD, <time>), which
htmldate handles. Looks in date-like elements first, then the start of the article text.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from lxml import etree
from lxml import html as lxml_html

# Genitive (as used in dates) and nominative/short forms → month number.
_MONTHS: dict[str, int] = {}
for _n, _forms in enumerate(
    [
        "січня січень січ января январь янв",
        "лютого лютий лют февраля февраль фев",
        "березня березень бер марта март мар",
        "квітня квітень квіт апреля апрель апр",
        "травня травень трав мая май",
        "червня червень черв июня июнь июн",
        "липня липень лип июля июль июл",
        "серпня серпень серп августа август авг",
        "вересня вересень вер сентября сентябрь сен сент",
        "жовтня жовтень жовт октября октябрь окт",
        "листопада листопад лист ноября ноябрь ноя",
        "грудня грудень груд декабря декабрь дек",
    ],
    start=1,
):
    for _f in _forms.split():
        _MONTHS[_f] = _n

_WORDY = re.compile(
    r"\b(\d{1,2})\s+(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?,?\s+(\d{4})",
    re.I,
)
_NUMERIC = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_DATE_HINT = re.compile(r"date|time|publish|posted|created|byline|meta|data|дата", re.I)


def parse_text_date(text: str, today: date | None = None) -> date | None:
    """First plausible date in ``text`` (1995 … tomorrow)."""
    today = today or date.today()
    candidates: list[tuple[int, date]] = []
    for m in _WORDY.finditer(text):
        try:
            d = date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        except (ValueError, KeyError):
            continue
        candidates.append((m.start(), d))
    for m in _NUMERIC.finditer(text):
        try:
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            continue
        candidates.append((m.start(), d))
    for _, d in sorted(candidates, key=lambda c: c[0]):
        if date(1995, 1, 1) <= d <= today + timedelta(days=1):
            return d
    return None


def find_text_date(
    page_html: str, article_text: str = "", today: date | None = None
) -> date | None:
    """Date from date-like elements of the page, else from the first lines of the article."""
    try:
        tree = lxml_html.fromstring(page_html)
    except (ValueError, etree.ParserError):
        tree = None
    if tree is not None:
        for bad in tree.xpath("//script|//style|//footer|//nav|//aside"):
            bad.drop_tree()
        checked = 0
        for el in tree.iter():
            if not isinstance(el.tag, str):
                continue
            attrs = " ".join(str(el.get(a, "")) for a in ("class", "id", "itemprop"))
            if el.tag == "time" or _DATE_HINT.search(attrs):
                text = " ".join(el.text_content().split())[:200]
                if text:
                    d = parse_text_date(text, today)
                    if d:
                        return d
                    checked += 1
                    if checked > 40:
                        break
    return parse_text_date(article_text[:400], today) if article_text else None
