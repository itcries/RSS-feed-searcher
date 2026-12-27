"""SEO checklist for a draft (no AI): what is right, what to fix, and a 0–100 score."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from contentfetch.core.rank.text import tokenize

_H = re.compile(r"^(#{1,6})\s+(.+)$", re.M)
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
TAKEAWAYS = ("коротко про головне", "коротко о главном", "key takeaways")
FAQ = ("часті питання", "частые вопросы", "faq", "поширені запитання")


def _takeaways_text(md: str) -> str | None:
    """Text of the «Коротко про головне» block (up to the next heading), or None."""
    lines = md.splitlines()
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#") and any(t in line.lower() for t in TAKEAWAYS):
            out = []
            for nxt in lines[i + 1 :]:
                if nxt.lstrip().startswith("#"):
                    break
                out.append(nxt)
            return "\n".join(out).strip()
    return None


# Details that don't belong in meta tags: money, article/paragraph numbers, dates, day counts.
_META_DETAIL_RE = re.compile(
    r"\d[\d\s.,]*\s*(?:грн|₴|uah|\$|€|гривен\w*|днів|дні|день|календарн\w*)"
    r"|(?:ст\.|стат\w*|п\.|пункт\w*|ч\.|частин\w*|№)\s*\d+"
    r"|\b\d{1,2}\.\d{1,2}\.\d{2,4}\b"
    r"|судов\w* збір\w*",
    re.IGNORECASE,
)


@dataclass
class Check:
    name: str
    ok: bool  # True = passed
    detail: str
    weight: int = 1
    fix: str = ""  # an instruction for Claude when it fails


def _stems(text: str) -> set[str]:
    return {w for w in tokenize(text, drop_stopwords=True) if len(w) > 1}


def _has_key(text: str, keyword: str, share: float = 0.75) -> bool:
    words = _stems(keyword)
    return bool(words) and len(words & _stems(text)) >= share * len(words)


def _count_key(text: str, keyword: str) -> int:
    """Sentences that contain (most of) the keyword: a density measure tolerant of cases."""
    return sum(1 for s in re.split(r"(?<=[.!?…])\s+|\n+", text) if _has_key(s, keyword))


def key_usage(md: str, keys: list[str]) -> list[dict[str, Any]]:
    """Per key: exact uses and sentences with a diluted form (counted here, not by Claude)."""
    text = _LINK.sub(r"\1", md)
    rows = []
    for k in keys:
        exact = exact_count(text, k)
        rows.append({"key": k, "exact": exact, "diluted": max(0, _count_key(text, k) - exact)})
    return rows


def _bold_headings(md: str) -> list[str]:
    """Whole lines in bold that act as a subheading; questions inside the FAQ are fine."""
    found, in_faq = [], False
    for line in md.splitlines():
        if head := _H.match(line):
            if len(head.group(1)) <= 2:
                in_faq = any(t in line.lower() for t in FAQ)
        elif not in_faq and (m := re.fullmatch(r"\s*\*\*([^*]{8,150})\*\*\s*", line)):
            found.append(m.group(1).strip())
    return found


def check_draft(
    markdown: str,
    keyword: str,
    meta_title: str = "",
    meta_description: str = "",
    seo_keys: list[str] | None = None,
    lsi: list[str] | None = None,
    company: str = "",
    site_url: str = "",
) -> list[Check]:
    md = markdown.strip()
    heads = [(len(m.group(1)), m.group(2).strip()) for m in _H.finditer(md)]
    h1 = [t for lvl, t in heads if lvl == 1]
    h2 = [t for lvl, t in heads if lvl == 2]
    body = _H.sub("", md)
    words = len(body.split())
    first100 = " ".join(body.split()[:100])
    checks: list[Check] = []
    add = checks.append

    add(Check("One H1", len(h1) == 1, f"{len(h1)} H1 headings", 2,
              "Залиш рівно один заголовок H1 на початку статті."))  # fmt: skip
    add(Check("Main keyword in H1", bool(h1) and _has_key(h1[0], keyword), h1[0] if h1 else "—", 3,
              f"Додай головний ключ «{keyword}» у заголовок H1 природно."))  # fmt: skip
    add(Check("Main keyword in the first 100 words", _has_key(first100, keyword), "", 2,
              f"Вжий головний ключ «{keyword}» у перших 100 словах (у «Коротко про головне» або першому абзаці)."))  # fmt: skip
    in_h2 = sum(1 for t in h2 if _has_key(t, keyword, 0.6))
    add(Check("Main keyword in 1–2 H2", 1 <= in_h2 <= 3, f"{in_h2} of {len(h2)} H2", 1,
              "Вжий головний ключ (або близьку форму) в одному-двох підзаголовках H2."))  # fmt: skip
    n = _count_key(body, keyword)
    per = words / n if n else 0
    dens_ok = n > 0 and 100 <= per <= 350
    add(Check("Keyword density (exact + diluted)", dens_ok,
              f"{n} times in {words} words (≈ once per {per:.0f} words; aim 150–250)" if n else "not used in the text",
              2, "Вирівняй частоту головного ключа (прямі + розбавлені входження): приблизно раз "
              "на 150–250 слів, не частіше разу на абзац."))  # fmt: skip
    exact = exact_count(md, keyword)
    add(Check("Exact-match main keyword (2–5)", 2 <= exact <= 5, f"{exact} exact", 2,
              f"Додай пряме входження головного ключа «{keyword}» (точно як написано): у H1 або "
              "перших 100 словах і ще 1–2 рази в тексті; решта — розбавлені форми."))  # fmt: skip
    add(Check("Headings structure", len(h2) >= 3, f"{len(h2)} H2", 1,
              "Розбий статтю на щонайменше 3 розділи H2 з конкретними підзаголовками."))  # fmt: skip
    h3 = [t for lvl, t in heads if lvl == 3]
    need_h3 = 2 if words < 1000 else 4
    add(Check(f"H3 subheadings ({need_h3}+)", len(h3) >= need_h3, f"{len(h3)} H3", 1,
              "Розбий великі розділи H2 на логічні H3 (вужче питання, випадок, документ, етап); "
              "щонайменше половина H3 — з додатковими ключами."))  # fmt: skip
    sub = [t for lvl, t in heads if lvl in (2, 3, 4)
           and not any(x in t.lower() for x in TAKEAWAYS + FAQ)]  # fmt: skip
    keyed = [t for t in sub if any(_has_key(t, k) for k in [keyword, *(seo_keys or [])])]
    add(Check("Keys in H2–H4 (40%+)", bool(sub) and len(keyed) >= 0.4 * len(sub),
              f"{len(keyed)} of {len(sub)} headings", 1,
              "Додай ключі (прямо або розбавлено, щоразу інший) приблизно в половину "
              "підзаголовків H2–H4."))  # fmt: skip
    fake = _bold_headings(md)
    add(Check("No bold lines instead of headings", not fake, "; ".join(fake)[:120] or "ok", 1,
              "Зроби ці жирні рядки справжніми підзаголовками «### …»: " + "; ".join(fake)))  # fmt: skip
    low = md.lower()
    add(Check("«Коротко про головне» block", any(t in low for t in TAKEAWAYS), "", 2,
              "Додай одразу після H1 блок «Коротко про головне» з 3–5 пунктами."))  # fmt: skip
    tk = _takeaways_text(md)
    if tk is not None:
        tk_words = len(tk.split())
        add(Check("«Коротко про головне» is short (≤ 90 words)", tk_words <= 90,
                  f"{tk_words} words", 1,
                  "Скороти «Коротко про головне»: 3 факти-відповіді й до 2 пунктів про нас, по одному реченню до 18 слів, "
                  "без пояснень; деталі перенеси в розділи."))  # fmt: skip
    add(Check("FAQ block", any(t in low for t in FAQ), "", 1,
              "Додай наприкінці блок «Часті питання» з 3–5 питаннями й короткими відповідями."))  # fmt: skip
    if company:
        name = re.search(r"«([^»]+)»", company)
        brand = name.group(1).lower() if name else ""
        add(Check("How we help section", bool(brand) and brand in low, brand or "—", 1,
                  "Додай розділ H2 про те, як наша компанія допоможе в цій ситуації."))  # fmt: skip
        mentions = low.count(brand) if brand else 0
        add(Check("Company mentioned 2+ times", mentions >= 2, f"{mentions}×", 1,
                  "Згадай компанію ще раз: одне речення в першій половині статті (що ми "
                  "допомагаємо саме в таких ситуаціях) і заклик наприкінці."))  # fmt: skip
    add(Check("Meta title ≤ 60 chars with the keyword",
              0 < len(meta_title) <= 60 and _has_key(meta_title, keyword, 0.6),
              f"{len(meta_title)} chars" if meta_title else "missing", 2,
              f"Напиши Meta title до 60 символів із головним ключем «{keyword}»."))  # fmt: skip
    add(Check("Meta description 120–155 chars", 120 <= len(meta_description) <= 160,
              f"{len(meta_description)} chars" if meta_description else "missing", 1,
              "Напиши Meta description на 120–155 символів: користь для читача і заклик."))  # fmt: skip
    extra = _META_DETAIL_RE.findall(f"{meta_title} {meta_description}")
    add(Check("Meta tags without fees, numbers or dates", not extra,
              ", ".join(dict.fromkeys(e.strip() for e in extra))[:80] if extra else "ok", 1,
              "Прибери з Meta title і Meta description суми, номери статей, дати й строки — "
              "лишай тему, користь і заклик."))  # fmt: skip
    if seo_keys:
        used = [r["key"] for r in key_usage(md, seo_keys) if r["exact"]]
        add(Check("Every extra SEO key used word for word", len(used) == len(seo_keys),
                  f"{len(used)} of {len(seo_keys)}", 1,
                  "Додай прямі входження ключів (слово в слово, без зміни відмінків і порядку): "
                  + "; ".join(k for k in seo_keys if k not in used)))  # fmt: skip
        if words >= 120 * len(seo_keys):
            once = [r["key"] for r in key_usage(md, seo_keys) if r["exact"] + r["diluted"] < 2]
            add(Check("Extra SEO keys used 2+ times", len(once) <= 0.3 * len(seo_keys),
                      f"{len(seo_keys) - len(once)} of {len(seo_keys)}", 1,
                      "Вжий ще раз у розбавленій формі, в іншому розділі й поруч із сутністю "
                      "(орган, документ, строк): " + "; ".join(once)))  # fmt: skip
    if lsi:
        used_lsi = [p for p in lsi if _has_key(md, p, 1.0)]
        add(Check("LSI phrases used", len(used_lsi) >= 0.4 * len(lsi),
                  f"{len(used_lsi)} of {len(lsi)}", 1,
                  "Природно вжий більше LSI-фраз: "
                  + ", ".join(p for p in lsi if p not in used_lsi)[:600]))  # fmt: skip
    links = _LINK.findall(md)
    if site_url and company:
        from contentfetch.core.sites import page_kind

        host0 = re.sub(r"^https?://(www\.)?", "", site_url).strip("/")
        case_links = [u for _, u in links if host0 in u and page_kind(u) == "case"]
        add(Check("Our case result shown (link to a case)", bool(case_links),
                  f"{len(case_links)} case link(s)", 1,
                  "Наведи 1–2 наші кейси з тієї ж або суміжної теми (ситуація → що зробили → "
                  "результат) з посиланням на сторінку кейсу."))  # fmt: skip
    if site_url:
        host = re.sub(r"^https?://(www\.)?", "", site_url).strip("/")
        internal = [u for _, u in links if host and host in u]
        add(Check("Internal links (2+)", len(internal) >= 2, f"{len(internal)} links to our site", 1,
                  "Додай 2–4 внутрішні посилання на наші сторінки з природними анкорами."))  # fmt: skip
    if re.search(r"купап|кодекс|наказ\w* .{0,40}№|закон\w* україни|закон\w* украины", md, re.I):
        official = [
            u for _, u in links if re.match(r"https?://(zakon\.rada|reyestr\.court)\.gov\.ua/", u)
        ]
        add(Check("Laws link to official sources", bool(official),
                  f"{len(official)} link(s) to zakon.rada.gov.ua / the court register", 1,
                  "Постав посилання на zakon.rada.gov.ua при першій згадці кожного закону чи "
                  "наказу; номери справ — на реєстр судових рішень."))  # fmt: skip
    add(Check("Length 800+ words", words >= 800, f"{words} words", 1,
              "Розшир статтю до щонайменше 800 слів за рахунок корисної конкретики."))  # fmt: skip
    checks += ai_search_checks(md, keyword)
    long_paras = sum(1 for p in body.split("\n\n") if len(p.split()) > 120)
    add(Check("Short paragraphs", long_paras == 0, f"{long_paras} paragraphs over 120 words", 1,
              "Розбий довгі абзаци на короткі (2–4 речення)."))  # fmt: skip
    return checks


def score(checks: list[Check]) -> int:
    total = sum(c.weight for c in checks) or 1
    return round(100 * sum(c.weight for c in checks if c.ok) / total)


def fix_instructions(checks: list[Check]) -> str:
    """Comments for the rewrite flow: one line per failed check."""
    return "\n".join(f"- {c.fix}" for c in checks if not c.ok and c.fix)


# --------------------------------------------------------------------------- AI search

_DANGLING = re.compile(
    r"^(це|цей|ця|ці|він|вона|воно|вони|як зазначено|як уже|у такому разі|в такому разі|"
    r"таким чином|отже|это|он|она|они|как указано|в таком случае|таким образом)\b",
    re.I,
)
_QWORDS = re.compile(
    r"^(як|що|чи|коли|скільки|де|чому|який|яка|які|хто|навіщо|куди|"
    r"как|что|ли|когда|сколько|где|почему|какой|какая|какие|кто|зачем|куда)\b",
    re.I,
)


def _sections(md: str) -> list[tuple[str, list[str]]]:
    """(H2 heading, its paragraphs) — paragraphs are blocks split by blank lines."""
    out: list[tuple[str, list[str]]] = []
    cur: tuple[str, list[str]] | None = None
    for block in re.split(r"\n\s*\n", md):
        b = block.strip()
        if not b:
            continue
        m = re.match(r"^##\s+(.+)$", b.split("\n")[0])
        if m and not b.startswith("###"):
            cur = (m.group(1).strip(), [])
            out.append(cur)
            rest = "\n".join(b.split("\n")[1:]).strip()
            if rest:
                cur[1].append(rest)
        elif cur is not None:
            cur[1].append(b)
    return out


def _is_prose(block: str) -> bool:
    return not re.match(r"^(\s*[-*+]\s|\s*\d+[.)]\s|\||#|>)", block)


def ai_search_checks(md: str, keyword: str) -> list[Check]:
    """Checks for being quoted in AI answers: answer-first, self-contained, question headings."""
    checks: list[Check] = []
    sections = _sections(md)
    content = [(h, ps) for h, ps in sections
               if not any(t in h.lower() for t in TAKEAWAYS + FAQ)]  # fmt: skip
    # Opening answer: the first prose paragraph of the article (after H1 / takeaways).
    paras = [b.strip() for b in re.split(r"\n\s*\n", md) if b.strip()]
    opening = next((p for p in paras if _is_prose(p) and not p.startswith("#")), "")
    ow = len(opening.split())
    checks.append(Check(
        "AI: answer-first opening (40–80 words, with the key)",
        15 <= ow <= 90 and _has_key(opening, keyword, 0.6), f"{ow} words", 2,
        "Зроби перший абзац прямою відповіддю на головний запит (40–60 слів) з головним "
        "ключем: визначення або «так/ні, якщо…» простими словами.",
    ))  # fmt: skip
    if content:
        good = 0
        for _, ps in content:
            first = next((p for p in ps if p.strip()), "")
            if first and _is_prose(first) and 15 <= len(first.split()) <= 90:
                good += 1
        share = good / len(content)
        checks.append(Check(
            "AI: sections start with a direct answer", share >= 0.7,
            f"{good} of {len(content)} H2 sections", 2,
            "Почни кожен розділ H2 абзацом-відповіддю на 40–60 слів, який сам по собі "
            "відповідає на питання з підзаголовка; деталі — після нього.",
        ))  # fmt: skip
        short = 0
        for _, ps in content:
            first = next((p for p in ps if p.strip()), "")
            sent = re.split(r"(?<=[.!?])\s", first.strip(), maxsplit=1)[0] if first else ""
            if sent and _is_prose(first) and len(sent.split()) <= 30:
                short += 1
        checks.append(Check(
            "AI: first sentence of a section answers (≤ 30 words)", short >= 0.7 * len(content),
            f"{short} of {len(content)} H2 sections", 1,
            "Почни кожен розділ H2 одним реченням до 25 слів, яке саме відповідає на питання з "
            "підзаголовка (предмет + відповідь + умова або строк).",
        ))  # fmt: skip
    dangling = [p for p in paras if _is_prose(p) and _DANGLING.match(p)]
    checks.append(Check(
        "AI: self-contained paragraphs", len(dangling) <= 1,
        f"{len(dangling)} paragraphs start with «це/він/отже…»", 1,
        "Перепиши початки абзаців, що починаються з «це», «він», «отже», «як зазначено» "
        "тощо: назви предмет повністю, щоб абзац був зрозумілий окремо.",
    ))  # fmt: skip
    heads = [m.group(1).strip() for m in re.finditer(r"^#{2,3}\s+(.+)$", md, re.M)]
    heads = [h for h in heads if not any(t in h.lower() for t in TAKEAWAYS + FAQ)]
    qs = [h for h in heads if h.endswith("?") or _QWORDS.match(h)]
    checks.append(Check(
        "AI: question-style headings (40%+)", bool(heads) and len(qs) >= 0.4 * len(heads),
        f"{len(qs)} of {len(heads)}", 1,
        "Сформулюй більше підзаголовків як питання, які люди ставлять у пошуку чи чаті "
        "(«Чи можна…», «Скільки триває…», «Що робити, якщо…»).",
    ))  # fmt: skip
    has_steps = bool(re.search(r"^\s*1[.)]\s", md, re.M))
    has_table = bool(re.search(r"^\|?\s*:?-{3,}", md, re.M))
    checks.append(Check(
        "AI: numbered steps or a table", has_steps or has_table,
        ", ".join(x for x, y in (("steps", has_steps), ("table", has_table)) if y) or "none", 1,
        "Оформи процедуру нумерованими кроками (дія, хто/де, строк) або порівняння — таблицею.",
    ))  # fmt: skip
    fresh = bool(re.search(r"станом на|оновлено|по состоянию на|обновлено", md, re.I))
    checks.append(Check(
        "AI: freshness («станом на …»)", fresh, "", 1,
        "Додай «станом на [дата]» там, де правила, строки чи суми можуть змінитися.",
    ))  # fmt: skip
    return checks


def _norm(text: str) -> str:
    return " ".join(
        re.sub(r"[^\w\s-]", " ", text.lower().replace("’", "'").replace("ʼ", "'")).split()
    )


def exact_count(md: str, keyword: str) -> int:
    """Exact (direct) occurrences of the phrase, ignoring case and punctuation."""
    k = _norm(keyword)
    if not k:
        return 0
    # Not across lines or sentences; a dot after a short word is an abbreviation («130 ст. КУпАП»).
    parts = re.split(r"\n+|[!?…]+\s+|(?<=\w{4})\.\s+", md)
    pattern = re.compile(r"(?<!\w)" + re.escape(k) + r"(?!\w)")
    return sum(len(pattern.findall(_norm(part))) for part in parts)
