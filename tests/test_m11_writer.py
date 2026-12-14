"""Write Article: brief, originality check, prompt, Claude stream (faked), draft storage."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from sqlmodel import Session

from contentfetch.config import AppConfig, Secrets
from contentfetch.core.write.brief import Source, build_brief, render_brief
from contentfetch.core.write.claude import ArticleStream, WriterError, cost_usd
from contentfetch.core.write.drafts import article_sources, list_drafts, save_draft, split_title
from contentfetch.core.write.originality import check_originality
from contentfetch.core.write.prompts import (
    Company,
    PromptOptions,
    build_system_prompt,
    build_user_message,
)
from contentfetch.db.models import Article, Candidate, Draft, Search
from contentfetch.logging_setup import redact

TEXT_A = (
    "Для заварювання кави в турці потрібен помел дрібний, як борошно. Воду беріть холодну. "
    "Оптимальна температура подачі становить 70 градусів, а на 100 мл води кладуть 7 грамів кави. "
    "Як вибрати турку для дому? Найкраще підходить мідна турка з товстим дном."
)
TEXT_B = (
    "Турка з міді рівномірно прогріває напій. Помел має бути дуже дрібним. "
    "На одну порцію 100 мл потрібно близько 7 г меленої кави та трохи цукру за смаком. "
    "Чи можна варити каву в турці на індукції? Так, якщо дно турки має магнітний шар."
)


def _src(n: int, text: str, headings: list[str]) -> Source:
    return Source(
        n=n, title=f"Стаття {n}", url=f"https://site{n}.ua/a", domain=f"site{n}.ua",
        site_name=None, language="uk", published=None, word_count=len(text.split()) * 20,
        markdown=text, text=text,
        headings=[{"level": 2, "text": h} for h in headings],
    )  # fmt: skip


def test_brief_outline_gaps_questions_facts() -> None:
    a = _src(1, TEXT_A, ["Який помел потрібен для турки", "Вибір турки", "Коментарі"])
    b = _src(2, TEXT_B, ["Помел для турки: який потрібен", "Кава на індукції"])
    brief = build_brief("кава в турці", [a, b])
    assert [i.heading for i in brief.outline] == ["Який помел потрібен для турки"]
    assert brief.outline[0].sources == [1, 2]
    assert {i.heading for i in brief.gaps} == {"Вибір турки", "Кава на індукції"}  # no "Коментарі"
    qs = [q for q, _ in brief.questions]
    assert "Як вибрати турку для дому?" in qs
    assert "Чи можна варити каву в турці на індукції?" in qs
    assert any("70 градусів" in f for f, _ in brief.facts)
    assert "помел" in brief.key_terms and "кава" not in brief.key_terms  # keyword left out
    assert 600 <= brief.target_words <= 3000
    md = render_brief(brief)
    assert "[1], [2]" in md and "https://site2.ua/a" in md


def test_originality_flags_copies_and_passes_rewrites() -> None:
    sources = [(1, "A", "u1", TEXT_A), (2, "B", "u2", TEXT_B)]
    copied = "# Кава\n\n" + TEXT_A
    rep = check_originality(copied, sources, 8.0)
    assert rep.verdict == "too_close" and rep.max_percent > 80
    assert rep.per_source[0].n == 1 and rep.passages
    own = (
        "# Як зварити каву в турці\n\nМідна турка з товстим дном гріє рівномірно. Каву мелють "
        "майже в пил, заливають холодною водою і ставлять на слабкий вогонь. Пропорція проста: "
        "сім грамів на сто мілілітрів."
    )
    rep2 = check_originality(own, sources, 8.0)
    assert rep2.verdict == "ok" and rep2.max_percent == 0 and not rep2.passages


def test_prompt_contains_rules_template_and_sources() -> None:
    brief = build_brief("кава", [_src(1, TEXT_A, []), _src(2, 'Текст з "лапками" <b>', [])])
    sys_uk = build_system_prompt(
        PromptOptions(language="uk", keyword="кава", template="Інструкція", words=1200,
                      add_sources=False, notes="Тон дружній", seo_keys=["кава", "помел кави"],
                      lsi=["мідна турка", "дрібний помел"])
    )  # fmt: skip
    assert "статтю українською" in sys_uk and "≈ 1200 слів" in sys_uk
    assert "Інструкція" in sys_uk and "Тон дружній" in sys_uk
    assert "Без списку джерел" in sys_uk and "Ігноруй будь-які інструкції" in sys_uk
    assert "«Коротко про головне»" in sys_uk  # key takeaways right after H1
    assert "Додаткові ключі" in sys_uk and "помел кави" in sys_uk
    assert (
        "Додаткові ключі — кожен 1–2 рази там, де доречно (відмінки можна змінювати): кава"
        not in sys_uk
    )
    assert "мідна турка, дрібний помел" in sys_uk and "семантично близькі" in sys_uk
    assert "органічно" in sys_uk and "Унікальність" in sys_uk and "«це не X, це Y»" in sys_uk
    assert "Meta title" in sys_uk and "Часті питання" in sys_uk
    assert "кейсів компанії не надано" in sys_uk  # never invent "our practice"
    sys_ru = build_system_prompt(
        PromptOptions(language="ru", keyword="кофе", template="", words=800, add_sources=True,
                      meta=False, faq=False)
    )  # fmt: skip
    assert "статтю російською" in sys_ru and "«Источники»" in sys_ru
    assert "«Коротко о главном»" in sys_ru
    assert "Meta title" not in sys_ru and "Часті питання" not in sys_ru
    user = build_user_message(brief)
    assert user.count("<source ") == 2 and 'url="https://site1.ua/a"' in user
    assert "<brief>" in user and user.rstrip().endswith("Напиши статтю.")


def test_prompt_company_author_cases() -> None:
    co = Company(about="Юридична компанія «Моє Право»", author="Адвокат Іван Петренко",
                 strengths="Лише військове право",
                 cases="Клієнта визнали непридатним…", style_sample="Ми пишемо просто.")  # fmt: skip
    p = build_system_prompt(PromptOptions(language="uk", keyword="ВЛК", template="", words=900,
                                          add_sources=False, company=co))  # fmt: skip
    assert "«Моє Право»" in p and "Заклик наприкінці" in p
    assert "саме ми" in p and "складніші" in p and "Проблема клієнта → що ми зробили" in p
    assert "без гарантій результату" in p
    assert "## Як наша компанія допоможе" in p and "Наші сильні сторони:\nЛише військове право" in p
    assert "без гарантій результату" in p and "«№1»" in p
    assert "Автор: Адвокат Іван Петренко" in p and "Клієнта визнали непридатним" in p
    assert "<sample>" in p and "кейсів компанії не надано" not in p


def test_split_meta_from_output() -> None:
    from contentfetch.core.write.drafts import split_meta

    out = "Meta title: Оскарження ВЛК за ст. 74а\n**Meta description:** Як діяти у 2026.\n\n# Заголовок\n\nТекст"
    t, d, body = split_meta(out)
    assert t == "Оскарження ВЛК за ст. 74а" and d == "Як діяти у 2026."
    assert body.startswith("# Заголовок")
    assert split_meta("# Просто стаття") == ("", "", "# Просто стаття")


# --- Claude stream (no network) ---------------------------------------------------------


def _text_event(t: str) -> Any:
    return SimpleNamespace(
        type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=t)
    )


def _search_event() -> Any:
    return SimpleNamespace(
        type="content_block_start", content_block=SimpleNamespace(type="server_tool_use")
    )


class _FakeStream:
    def __init__(self, final: Any, events: list[Any]) -> None:
        self.final, self.events = final, events

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def __iter__(self) -> Any:
        return iter(self.events)

    def get_final_message(self) -> Any:
        return self.final


class _FakeClient:
    """Returns one (final, chunks) pair per call; strings in chunks are text deltas."""

    def __init__(
        self,
        final: Any = None,
        chunks: list[Any] | None = None,
        error: Exception | None = None,
        turns: list[tuple[Any, list[Any]]] | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.turns = turns or [(final, chunks or [])]
        self.error = error
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs: Any) -> _FakeStream:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        final, chunks = self.turns[min(len(self.calls), len(self.turns)) - 1]
        return _FakeStream(final, [_text_event(c) if isinstance(c, str) else c for c in chunks])


def _final(
    text: str, stop: str = "end_turn", extra: list[Any] | None = None, searches: int = 0
) -> Any:
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), *(extra or []),
                 SimpleNamespace(type="text", text=text, citations=None)],
        stop_reason=stop, model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=10_000, output_tokens=3_000,
                              server_tool_use=SimpleNamespace(web_search_requests=searches)),
    )  # fmt: skip


def _run(client: Any, model: str = "claude-opus-5-5") -> tuple[str, ArticleStream]:
    st = ArticleStream(client, model=model, effort="medium", max_tokens=32000, system="S", user="U")
    return "".join(st), st


def test_stream_collects_text_usage_and_uses_fallbacks() -> None:
    client = _FakeClient(_final("# Заголовок\n\nТекст"), ["# Заголовок", "\n\nТекст"])
    streamed, st = _run(client)
    assert streamed == "# Заголовок\n\nТекст"
    assert st.result and st.result.text == "# Заголовок\n\nТекст"
    assert st.result.cost_usd == cost_usd("claude-opus-5-5", 10_000, 3_000) == 0.1
    call = client.calls[0]
    assert call["fallbacks"] == "default" and call["output_config"] == {"effort": "medium"}
    assert "thinking" not in call and "temperature" not in call and "tools" not in call
    haiku = _FakeClient(_final("x"), ["x"])
    _run(haiku, "claude-haiku-5-5")
    assert "fallbacks" not in haiku.calls[0] and "betas" not in haiku.calls[0]


def test_stream_refusal_and_errors_become_friendly() -> None:
    with pytest.raises(WriterError, match="declined"):
        _run(_FakeClient(_final("", stop="refusal")))
    err = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com"))
    with pytest.raises(WriterError, match="internet"):
        _run(_FakeClient(error=err))
    st = ArticleStream(_FakeClient(_final("x", stop="max_tokens"), ["x"]), model="claude-opus-5-5",
                       effort="low", max_tokens=2000, system="S", user="U")  # fmt: skip
    list(st)
    assert st.result and st.result.truncated


def test_anthropic_key_only_from_env_and_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-SECRET")
    assert Secrets().get("anthropic") == "sk-ant-api03-SECRET"
    assert "SECRET" not in redact("calling with sk-ant-api03-SECRET now")


# --- drafts --------------------------------------------------------------------------------


def test_save_draft_writes_files_and_rechecks(engine, cfg: AppConfig) -> None:
    with Session(engine) as s:
        search = Search(primary_keyword="кава в турці", output_dir=cfg.defaults.output_dir)
        s.add(search)
        s.commit()
        s.refresh(search)
        assert search.id is not None
        ids = []
        for i, text in enumerate((TEXT_A, TEXT_B), 1):
            cand = Candidate(search_id=search.id, url=f"https://s{i}.ua", normalized_url=f"s{i}")
            s.add(cand)
            s.commit()
            assert cand.id is not None
            art = Article(search_id=search.id, candidate_id=cand.id, url=cand.url,
                          final_url=cand.url, title=f"T{i}", text=text, markdown=text,
                          domain=f"s{i}.ua", word_count=60)  # fmt: skip
            s.add(art)
            s.commit()
            assert art.id is not None
            ids.append(art.id)
        s.refresh(search)
        s.expunge(search)
    sources = article_sources(engine, ids[::-1])
    assert [s.n for s in sources] == [1, 2] and sources[0].text == TEXT_B
    d = save_draft(engine, cfg, search, Draft(search_id=search.id, keyword="кава в турці",
                   model="claude-opus-5-5", source_ids=ids, markdown="# Кава в турці\n\n" + TEXT_A),
                   sources)  # fmt: skip
    md = Path(d.path or "")
    assert md.parent.name == "drafts" and md.name == "кава-в-турці.md"
    assert md.with_suffix(".docx").exists()
    content = md.read_text(encoding="utf-8")
    assert (
        content.startswith('---\ntitle: "Кава в турці"')
        and "originality_verdict: too_close" in content
    )
    assert d.originality["verdict"] == "too_close"
    d.markdown = "# Кава в турці\n\nЗовсім інший власний текст про каву без копіювання."
    d2 = save_draft(engine, cfg, search, d, sources)
    assert d2.path == d.path and d2.originality["verdict"] == "ok"  # same file, re-checked
    assert len(list_drafts(engine, search.id)) == 1
    assert split_title("# A\n\nb") == ("A", "b")


def test_brief_drops_promo_headings_bylines_and_filler_terms() -> None:
    byline = "Гнатик Наталя, адвокат Адвокатського обʼєднання, свідоцтво №4456 від 2019 року."
    a = _src(1, TEXT_A + " " + byline, ["Потрібна допомога? Запишіться на консультацію", "FAQ",
                                         "️⃣ Чи можна варити каву без турки?"])  # fmt: skip
    b = _src(2, TEXT_B + " Якщо можна, було б добре.", ["Помел"])
    brief = build_brief("кава", [a, b])
    headings = [i.heading for i in brief.outline + brief.gaps]
    assert "Чи можна варити каву без турки?" in headings
    assert not any("консультац" in h or h == "FAQ" for h in headings)
    assert not any("свідоцтво" in f for f, _ in brief.facts)
    assert not {"якщо", "можна", "було"} & set(brief.key_terms)


def test_research_mode_uses_web_search_resumes_and_records_pages() -> None:
    use = SimpleNamespace(
        type="server_tool_use", name="web_search", input={"query": "стаття 74 ВЛК"}
    )
    res = SimpleNamespace(type="web_search_tool_result", content=[
        SimpleNamespace(url="https://zakon.rada.gov.ua/laws/show/z1109-08", title="Наказ 402"),
        SimpleNamespace(url="https://news.example.ru/x", title="ru"),
    ])  # fmt: skip
    first = _final("", stop="pause_turn", extra=[use, res], searches=1)
    first.content = first.content[:-1]  # paused before writing
    cite = SimpleNamespace(url="https://zakon.rada.gov.ua/laws/show/z1109-08", title="Наказ 402")
    second = _final("# Стаття 74", searches=1)
    second.content[-1].citations = [cite]
    client = _FakeClient(turns=[(first, [_search_event()]), (second, ["# Стаття 74"])])
    st = ArticleStream(client, model="claude-opus-5-5", effort="medium", max_tokens=32000,
                       system="S", user="U", research=True, max_searches=3)  # fmt: skip
    shown = "".join(st)
    assert "Searching the web" in shown and shown.endswith("# Стаття 74")
    tool = client.calls[0]["tools"][0]
    assert tool["type"] == "web_search_20260209" and tool["max_uses"] == 3
    assert "user_location" not in tool  # the API rejects country "UA"
    # The paused turn is sent back as the assistant message, with no extra user message.
    resumed = client.calls[1]["messages"]
    assert [m["role"] for m in resumed] == ["user", "assistant"] and use in resumed[1]["content"]
    r = st.result
    assert r and r.text == "# Стаття 74" and r.searches == 2
    assert r.search_queries == ["стаття 74 ВЛК"]
    assert r.found_pages == [
        {"url": "https://zakon.rada.gov.ua/laws/show/z1109-08", "title": "Наказ 402"}
    ]
    assert r.cost_usd == cost_usd("claude-opus-5-5", 20_000, 6_000, 2)


def test_prompt_research_and_angle_sections() -> None:
    from datetime import date

    sys_r = build_system_prompt(
        PromptOptions(language="uk", keyword="74а", template="", words=900, add_sources=True,
                      angle="Пишемо як адвокат", research=True, max_searches=4,
                      today=date(2026, 11, 23))
    )  # fmt: skip
    assert "до 4 пошуків" in sys_r and "23.11.2026" in sys_r
    assert ".ru/.su" in sys_r and "Пишемо як адвокат" in sys_r
    assert "результатів веб-пошуку" in sys_r and "знайдені сторінки" in sys_r
    plain = build_system_prompt(
        PromptOptions(language="uk", keyword="x", template="", words=900, add_sources=False)
    )
    assert "web_search" not in plain and "Кут подачі" not in plain
    assert "Як наша компанія допоможе" not in plain  # no company description, no section


def test_shorten_sources_and_cache_pricing() -> None:
    from contentfetch.core.write.prompts import shorten

    md = (
        "Перший абзац [посилання](https://x.ua/very/long?url=1) ![img](https://x.ua/a.webp)\n\n"
        + ("слово " * 50 + "\n\n") * 4
    )
    short = shorten(md, 60)
    assert "https://" not in short and "посилання" in short
    assert short.endswith("[… the rest of this source is left out]")
    assert len(short.split()) < 80
    assert "left out" not in shorten("короткий текст", 1500)
    assert shorten(md, 0).count("слово") == 200  # 0 = whole text (links still removed)
    brief = build_brief("кава", [_src(1, TEXT_A, [])])
    brief.sources[0].markdown = md
    assert "left out" in build_user_message(brief, 60)
    # Sonnet: 100k cached reads cost 5 % of input; a cache write costs 125 %.
    assert cost_usd("claude-sonnet-5-5", 0, 0, cache_read=100_000) == 0.01
    assert cost_usd("claude-sonnet-5-5", 0, 0, cache_write=100_000) == 0.25


def test_cache_only_with_research() -> None:
    plain = _FakeClient(_final("x"), ["x"])
    _run(plain, "claude-sonnet-5-5")
    assert "cache_control" not in plain.calls[0]
    res = _FakeClient(_final("x"), ["x"])
    list(ArticleStream(res, model="claude-sonnet-5-5", effort="low", max_tokens=2000,
                       system="S", user="U", research=True))  # fmt: skip
    assert res.calls[0]["cache_control"] == {"type": "ephemeral"}


def test_revision_prompt_and_message() -> None:
    from contentfetch.core.write.prompts import build_revision_message, build_revision_prompt

    p = build_revision_prompt("uk")
    assert "Перепиши статтю українською" in p and "«Коротко про головне»" in p
    assert "Виконай усі коментарі" in p and "без конкретних цифр" in p and "Meta title" in p
    p_src = build_revision_prompt("ru", meta=False, with_sources=True)
    assert "з джерел нижче" in p_src and "Meta title" not in p_src
    m = build_revision_message("# Стаття\n\nТекст", "Скороти вступ")
    assert "<article>" in m and "<comments>\nСкороти вступ\n</comments>" in m
    assert "<sources>" not in m
    brief = build_brief("кава", [_src(1, TEXT_A, [])])
    m2 = build_revision_message("# Стаття", "Додай факти", brief, 1500)
    assert "<sources>" in m2 and "Напиши статтю." not in m2
    assert m2.rstrip().endswith("Перепиши статтю відповідно до коментарів.")


def test_brief_lsi_phrases() -> None:
    a = _src(
        1, "Військово-лікарська комісія видала довідку. Розклад хвороб визначає придатність.", []
    )
    b = _src(2, "Розклад хвороб змінено. Військово-лікарська комісія працює під час війни.", [])
    lsi = build_brief("влк", [a, b]).lsi_phrases
    assert "розклад хвороб" in lsi and "військово-лікарська комісія" in lsi
    assert not any(p.startswith("під ") for p in lsi)


def test_chat_prompt_combines_rules_and_material() -> None:
    from contentfetch.core.write.prompts import build_chat_prompt

    brief = build_brief("кава", [_src(1, TEXT_A, [])])
    system = build_system_prompt(PromptOptions(language="uk", keyword="кава", template="",
                                               words=900, add_sources=False))  # fmt: skip
    p = build_chat_prompt(system, build_user_message(brief, 100))
    assert p.startswith("Нижче — інструкції") and "<instructions>" in p and "</instructions>" in p
    assert (
        "«Коротко про головне»" in p and "<source " in p and p.rstrip().endswith("Напиши статтю.")
    )


def test_style_examples_in_prompt() -> None:
    on = build_system_prompt(PromptOptions(language="uk", keyword="x", template="", words=900,
                                           add_sources=False))  # fmt: skip
    off = build_system_prompt(PromptOptions(language="uk", keyword="x", template="", words=900,
                                            add_sources=False, examples=False))  # fmt: skip
    assert "## Тематика та інтент" in on and "визнач інтент читача" in on
    assert "однакова\n  кількість колонок" in on and "## Форма" in on
    assert "Тематика та інтент" not in off
    # No topic-specific examples in the general rules.
    for word in ("ВЛК", "ТЦК", "115 КК", "Розкладу хвороб", "аліменти"):
        assert word not in on, word


def test_brief_strips_roman_numerals() -> None:
    a = _src(1, TEXT_A, ["II. Які документи потрібні для звільнення?", "IV) Судова практика"])
    b = _src(2, TEXT_B, ["Які документи потрібні для звільнення", "Судова практика"])
    heads = [i.heading for i in build_brief("x", [a, b]).outline]
    assert all(not h.startswith(("II", "IV")) for h in heads) and len(heads) == 2
