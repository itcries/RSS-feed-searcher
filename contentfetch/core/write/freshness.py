"""Legal freshness: are the laws, orders, deadlines and amounts in a draft still current?

Claude checks the article's legal references and key claims with web search and answers
with a status line (OK / UPDATE) and a short list of what changed. Costs a little Claude API.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from contentfetch.config import AppConfig
from contentfetch.core.write.claude import ArticleStream, WriterError, make_client
from contentfetch.db.models import Draft

# Laws, orders, resolutions, articles, paragraphs: "наказ МОУ № 402", "постанова КМУ № 560",
# "Закон № 3633-IX", "стаття 23", "п. 13 ч. 1 ст. 23".
_REFS = re.compile(
    r"((?:наказ\w*|постанов\w*|закон\w*|приказ\w*|указ\w*|розпорядженн\w*|кодекс\w*)"
    r"[^.\n]{0,60}?№\s?[\w\-/]+|"
    r"(?:п\.|пункт\w*|ч\.|частин\w*)?\s?(?:\d+\s?)?(?:ч\.\s?\d+\s?)?(?:ст\.|стат\w*)\s?\d+[\w\-]*"
    r"(?:\s(?:Закону|Розкладу|КАС|КУпАП|ЦПК|ККУ|Кодексу)[^.,;\n]{0,50})?)",
    re.I,
)
_DEADLINES = re.compile(r"[^.\n]*\b\d+\s?(?:днів|дні|день|місяц\w*|рок\w*|грн|₴)[^.\n]*", re.I)


def legal_refs(markdown: str, limit: int = 25) -> list[str]:
    refs = [" ".join(m.group(0).split()) for m in _REFS.finditer(markdown)]
    return list(dict.fromkeys(r.strip(" ,;") for r in refs if len(r) > 4))[:limit]


def key_claims(markdown: str, limit: int = 12) -> list[str]:
    """Sentences with deadlines, fees and amounts (what goes out of date first)."""
    out = [" ".join(m.group(0).split()).strip(" -*") for m in _DEADLINES.finditer(markdown)]
    return list(dict.fromkeys(c for c in out if 10 <= len(c) < 300))[:limit]


SYSTEM = """Ти — юрист-редактор, який перевіряє актуальність статті. Сьогодні {today}.
Стаття написана {written}. Нижче — посилання на нормативні акти та ключові твердження зі строками
й сумами. Перевір веб-пошуком (до {searches} пошуків, лише українські та офіційні джерела,
ніколи .ru/.su), чи вони чинні станом на сьогодні: чи не змінено чи не скасовано акти, номери
статей і пунктів, строки, суми, процедури.

Відповідай українською, коротко, у форматі:
STATUS: OK — якщо все чинне; або STATUS: UPDATE — якщо щось застаріло чи змінилося.
Далі список (до 8 пунктів): що саме змінилося, як має бути зараз, джерело (посилання).
Якщо щось не вдалося перевірити — так і напиши. Нічого не вигадуй."""


def check_draft(
    cfg: AppConfig, api_key: str, d: Draft, client: object | None = None
) -> tuple[str, str, float]:
    """(status "ok"/"update"/"error", notes, cost $). Uses research mode, low effort."""
    refs = legal_refs(d.markdown)
    claims = key_claims(d.markdown)
    if not refs and not claims:
        return "ok", "No legal references, deadlines or amounts to check.", 0.0
    created = d.created_at.date() if d.created_at else date.today()
    user = (
        f"Тема: {d.title or d.keyword}\n\nНормативні посилання:\n"
        + "\n".join(f"- {r}" for r in refs)
        + "\n\nКлючові твердження:\n"
        + "\n".join(f"- {c}" for c in claims)
    )
    stream = ArticleStream(
        client or make_client(api_key), model=cfg.writer.model, effort="low", max_tokens=4000,
        system=SYSTEM.format(today=date.today().strftime("%d.%m.%Y"),
                             written=created.strftime("%d.%m.%Y"), searches=4),
        user=user, research=True, max_searches=4,
    )  # fmt: skip
    try:
        for _ in stream:
            pass
    except WriterError as e:
        return "error", str(e), 0.0
    r = stream.result
    if r is None:
        return "error", "No answer.", 0.0
    text = r.text.strip()
    status = "update" if re.search(r"STATUS:\s*UPDATE", text, re.I) else "ok"
    return status, text, r.cost_usd


def save_result(engine: Engine, draft_id: int, status: str, notes: str, cost: float) -> None:
    with Session(engine) as s:
        d = s.get(Draft, draft_id)
        if d is None:
            return
        d.fresh_status, d.fresh_notes = status, notes
        d.fresh_checked_at = datetime.now(UTC)
        d.cost_usd = round(d.cost_usd + cost, 4)
        s.add(d)
        s.commit()


def due_drafts(engine: Engine, cfg: AppConfig, now: datetime | None = None) -> list[Draft]:
    """Drafts marked published (or reviewed) whose last check is older than the interval."""
    now = now or datetime.now(UTC)
    limit = now - timedelta(days=cfg.site.freshness_days)
    with Session(engine) as s:
        drafts = list(
            s.exec(select(Draft).where(col(Draft.status).in_(("published", "reviewed")))).all()
        )
    out = []
    for d in drafts:
        t = d.fresh_checked_at or d.created_at
        if t.tzinfo is None:
            t = t.replace(tzinfo=UTC)
        if t <= limit:
            out.append(d)
    return out
