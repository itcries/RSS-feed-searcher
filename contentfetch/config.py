"""Configuration: ``config.yaml`` (behaviour) + ``.env`` (secrets), validated with Pydantic."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
# On a server both live on the data volume (see Dockerfile): CONTENTFETCH_CONFIG / CONTENTFETCH_ENV.
ENV_PATH = Path(os.environ.get("CONTENTFETCH_ENV", PROJECT_ROOT / ".env"))

DateFilter = Literal["any", "year", "month", "week"]
OutputFormat = Literal["md", "json", "html", "txt", "docx", "merged_md", "merged_docx"]
ALL_FORMATS: tuple[str, ...] = ("md", "json", "html", "txt", "docx", "merged_md", "merged_docx")
FORMAT_LABELS = {
    "md": "Markdown (.md)",
    "json": "JSON (.json)",
    "html": "Clean HTML (.html)",
    "txt": "Plain text (.txt)",
    "docx": "Word (.docx)",
    "merged_md": "Merged Markdown (all articles + TOC)",
    "merged_docx": "Merged Word (all articles + TOC)",
}


def _expand(path: str | Path) -> Path:
    return Path(os.path.expandvars(str(path))).expanduser()


class SearchConfig(BaseModel):
    provider: Literal["searxng", "brave", "tavily", "serpapi"] = "searxng"
    searxng_url: str = "http://localhost:8888"
    results_per_query: int = Field(20, ge=1, le=100)
    max_pages_per_query: int = Field(3, ge=1, le=10)
    max_queries: int = Field(8, ge=1, le=30)
    candidate_multiplier: int = Field(4, ge=1, le=20)
    non_article_domains: list[str] = Field(
        default_factory=lambda: [
            "youtube.com", "youtu.be", "tiktok.com", "instagram.com", "facebook.com",
            "x.com", "twitter.com", "pinterest.com", "vimeo.com", "t.me",
        ]
    )  # fmt: skip
    # Ukrainian sites outside the .ua zone (used by "Ukrainian sites only" and the .ua bonus).
    ukrainian_domains: list[str] = Field(
        default_factory=lambda: [
            "uk.wikipedia.org", "liga.net", "censor.net", "obozrevatel.com", "unian.net",
            "suspilne.media", "kyivindependent.com", "zn.ua", "lb.ua", "nv.ua",
            "pravda.com.ua", "epravda.com.ua", "dou.ua", "ain.ua", "itc.ua", "dev.ua",
            "babel.ua", "hromadske.ua", "texty.org.ua", "rbc.ua", "tsn.ua", "24tv.ua",
        ]
    )  # fmt: skip
    # Never fetch these top-level domains.
    blocked_tlds: list[str] = Field(default_factory=lambda: ["ru", "su"])
    # URL path segments that mark a site's language section (e.g. site.ua/ru/...).
    language_sections: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "ru": ["ru", "rus"],
            "uk": ["ua", "uk", "ukr"],
            "en": ["en", "eng"],
        }
    )


# The most a search may ask of a page's length. Longer is not better: the best answers are
# often on short pages, and the long ones left over are encyclopaedias.
MAX_MIN_WORDS = 500


class DefaultsConfig(BaseModel):
    language: str = "uk"  # primary language: its version wins when a site has uk + ru copies
    languages: list[str] = Field(default_factory=lambda: ["uk", "ru"])  # accepted article languages
    region: str = "UA"
    ukrainian_sites_only: bool = True
    max_articles: int = Field(20, ge=1, le=500)
    date_filter: DateFilter = "any"
    min_words: int = Field(300, ge=0)
    formats: list[OutputFormat] = Field(default_factory=lambda: ["md", "json"])  # type: ignore[arg-type]
    output_dir: str = "~/ContentFetch/output"
    auto_save: bool = False


class FetchConfig(BaseModel):
    concurrency: int = Field(8, ge=1, le=64)
    per_domain_delay_seconds: float = Field(1.5, ge=0)
    timeout_seconds: float = Field(20, gt=0)
    retries: int = Field(2, ge=0, le=10)
    backoff_seconds: float = Field(2.0, ge=0)
    max_page_bytes: int = Field(5_000_000, ge=10_000)
    cache_days: int = Field(7, ge=0)
    respect_robots: bool = True
    use_playwright: bool = False
    enable_pdf: bool = False
    user_agent: str = "ContentFetch/0.1 (personal research tool; respects robots.txt)"


class ExtractConfig(BaseModel):
    skip_listing_pages: bool = True
    near_duplicate_distance: int = Field(10, ge=0, le=64)
    # A site's uk and ru versions of the same article (linked by hreflang): keep only the
    # primary-language one unless this is on.
    keep_translations: bool = False


class RankWeights(BaseModel):
    bm25: float = 25
    semantic: float = 30
    title_headings: float = 15
    freshness: float = 10
    depth: float = 12
    metadata: float = 8


class RankConfig(BaseModel):
    embedding_model: str = "paraphrase-multilingual-MiniLM-L12-v2"
    use_embeddings: bool = True
    weights: RankWeights = Field(default_factory=RankWeights)
    trusted_domains: dict[str, float] = Field(default_factory=dict)
    # Encyclopaedias describe a subject in general; they do not answer a client's question.
    blocked_domains: list[str] = Field(default_factory=lambda: ["wikipedia.org"])
    ukrainian_site_bonus: float = Field(5, ge=0, le=50)  # points for .ua / known Ukrainian sites


class SaveConfig(BaseModel):
    on_conflict: Literal["suffix", "skip"] = "suffix"
    transliterate_filenames: bool = False
    max_filename_length: int = Field(80, ge=20, le=200)
    download_images: bool = False


class PromptTemplate(BaseModel):
    """A reusable writing instruction for the Claude writer (Write page)."""

    name: str
    instructions: str


def _default_templates() -> list[PromptTemplate]:
    return [
        PromptTemplate(
            name="SEO-стаття",
            instructions=(
                "Повноцінна SEO-стаття для сайту. Вступ (2–3 речення) одразу відповідає на "
                "головне питання читача. Далі логічні розділи з підзаголовками H2/H3, де "
                "доречно — списки й короткий підсумок. Природно вживай ключову фразу в "
                "заголовку, вступі та кількох підзаголовках, без переспаму. Наприкінці — "
                "блок «Часті питання» з 3–5 питаннями й короткими відповідями."
            ),
        ),
        PromptTemplate(
            name="Інструкція (як зробити)",
            instructions=(
                "Практична покрокова інструкція. Коротко: що знадобиться. Далі нумеровані "
                "кроки з поясненням, чому саме так. Окремий розділ із типовими помилками "
                "та порадами. Без води, конкретні цифри (час, кількість, температура), "
                "якщо вони є в джерелах."
            ),
        ),
        PromptTemplate(
            name="Огляд і порівняння",
            instructions=(
                "Огляд-порівняння варіантів, про які пишуть джерела. Критерії вибору, "
                "плюси й мінуси кожного варіанта, порівняльна таблиця в Markdown, висновок: "
                "що кому підійде. Не вигадуй ціни чи характеристики, яких немає в джерелах."
            ),
        ),
        PromptTemplate(
            name="Коротка новина",
            instructions=(
                "Стислий новинний матеріал на 300–500 слів: що сталося, коли, хто, чому "
                "це важливо, що буде далі. Перший абзац містить головне. Нейтральний тон."
            ),
        ),
    ]


class WriterConfig(BaseModel):
    """Claude API writer: turns several gathered articles into one new article."""

    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = Field(32000, ge=2000, le=128000)
    max_sources: int = Field(10, ge=1, le=30)
    # Words of short answers taken from all sources together (never whole articles).
    answer_words: int = Field(700, ge=100, le=3000)
    # Originality check: share of the draft's 8-word phrases found in one source.
    max_overlap_percent: float = Field(8.0, ge=0, le=100)
    # Let Claude search the web while writing (checks facts, finds newer/extra information).
    research: bool = False
    max_searches: int = Field(5, ge=1, le=20)
    templates: list[PromptTemplate] = Field(default_factory=_default_templates)
    # The company's own material (E-E-A-T, call to action). Filled in Settings → Writing.
    company_about: str = (
        "Юридична компанія «Моє Право». Адвокати компанії допомагають у військових справах "
        "(ВЛК, ТЦК, мобілізація, відстрочки, звільнення зі служби), сімейних справах, спорах з "
        "банками й фінансовими компаніями щодо кредитів, справах про ДТП і за ст. 130 КУпАП, "
        "а також у кримінальних справах."
    )
    # What makes us different (only true, checkable things: no guarantees, no "the best").
    # Generic defaults for a law firm; edit them in Settings to match the firm exactly.
    strengths: str = (
        "- Адвокати, які щодня працюють із військовими, сімейними, кредитними, кримінальними "
        "справами та справами про ДТП.\n"
        "- Повний супровід: від аналізу документів і консультації до досудового оскарження та "
        "представництва в суді.\n"
        "- Індивідуальна стратегія під обставини клієнта, а не шаблонні рішення.\n"
        "- Чесна оцінка перспектив справи ще на першій консультації.\n"
        "- Знання актуальної судової практики та змін у законодавстві.\n"
        "- Прозорі умови співпраці й вартість, погоджені до початку роботи.\n"
        "- Конфіденційність і дотримання адвокатської таємниці.\n"
        "- Консультації онлайн для клієнтів з усієї України."
    )
    author: str = ""  # e.g. "Адвокат Іван Петренко, 8 років практики у військовому праві"
    cases: str = ""  # real examples of our work, one per paragraph
    style_sample: str = ""  # a paragraph from our site, for the tone
    meta: bool = True  # Meta title / description before the article
    faq: bool = True  # "Часті питання" block
    examples: bool = True  # "topic & intent" and "form" rules in the prompt
    ai_search: bool = True  # rules for being cited in AI Overviews / ChatGPT / Perplexity
    images: bool = True  # 3 WEBP images (hero + 2 infographics/illustrations) with alt text
    image_style: str = (  # our visual style, from the site's colours and font
        "Кольори: синій #0a5cf5 (акцент), темний #111827, фон #f5f7fa, білий, сірий текст "
        "#4b5565. Шрифт Manrope з кирилицею (пакет @fontsource/manrope; якщо недоступний — "
        "схожий геометричний без засічок): заголовки 800, підписи 500.\n"
        "Шапка, 1600×840. Фон білий із мʼяким переходом у #e9eefa і ледь помітною сіткою. Ліва "
        "половина, відступ 96 px, згори вниз: логотип; блакитна плашка-капсула з 2–3 словами "
        "через « · » ВЕЛИКИМИ літерами («ПРОТОКОЛ · СУД · АПЕЛЯЦІЯ»); заголовок на 2–3 рядки, "
        "76–80 px, #111827, одне головне слово синє; коротка синя риска; 1–2 рядки сірого "
        "пояснення 30 px; унизу «moyepravo.com.ua». Права половина: велике суцільне синє коло "
        "(діаметр близько 690 px) з двома тонкими блакитними кільцями навколо; на ньому трохи "
        "нахилений білий аркуш із назвою документа, сірими смугами замість тексту й синім "
        "штампом у рамці; перед аркушем 1–2 обʼємні предмети з теми (для ДТП — ключі від авто) і "
        "маленька картка-підказка з темною шапкою («Дійте одразу»). Предмети й картка не "
        "закривають написів на аркуші. Мʼякі тіні.\n"
        "Інфографіка, 1600×900. Угорі темна смуга #111827 заввишки 168 px: ліворуч синя "
        "вертикальна риска, білий заголовок 42 px і сірий підзаголовок, праворуч білий логотип. "
        "Нижче фон #f5f7fa і схема, що відповідає змісту: шкала строків із 4–5 пронумерованих "
        "кіл на лінії з білими картками під ними; кроки зі стрілками; порівняння у 2–3 колонках; "
        "чекліст документів; розгалуження «якщо… → то…». Головний елемент виділений синім, решта "
        "темні. Під схемою дві плашки: темна з висновком і біла з порадою (синій заголовок + "
        "рядок). Унизу праворуч «moyepravo.com.ua». Картки білі, заокруглення 16–20 px.\n"
        "Логотип — лише ці контури, без змін (на темному фоні #111827 заміни білим): "
        '<svg viewBox="0 0 151 100"><path d="M0 100V0h28l17 52 17-52h28v100H70V38L53 88H37L20 '
        '38v62z" fill="#111827"/><path d="M95 0h56v100H129V22H95z" fill="#111827"/><path d="M95 '
        '78h22v22H95z" fill="#0a5cf5"/></svg>; праворуч від знака у два рядки «МОЄ» / «ПРАВО» '
        "(Manrope 700), під ними синя риска на всю ширину й підпис «юридична компанія»."
    )


class SiteConfig(BaseModel):
    """Our website: own-site check, internal links, rank tracking, competitor gaps."""

    url: str = ""  # e.g. https://moepravo.ua
    max_pages: int = Field(200, ge=10, le=5000)  # pages read from the sitemap when indexing
    competitors: list[str] = Field(default_factory=list)  # domains for the gap analysis
    track_weekly: bool = True  # check positions of tracked keywords once a week
    rank_pages: int = Field(3, ge=1, le=5)  # result pages scanned per keyword (10 each)
    freshness_auto: bool = False  # monthly legal check of drafts (costs Claude API)
    freshness_days: int = Field(30, ge=7, le=365)
    batch_cost_limit: float = Field(3.0, ge=0.1, le=100)  # $ per "write next N" run
    # Google Search Console property: "sc-domain:example.com" or "https://example.com/".
    gsc_property: str = ""


class LoggingConfig(BaseModel):
    level: str = "INFO"
    file: str = "~/ContentFetch/logs/contentfetch.log"
    max_bytes: int = 5_000_000
    backups: int = 5


class DatabaseConfig(BaseModel):
    path: str = "~/ContentFetch/contentfetch.db"


class AppConfig(BaseModel):
    """Everything from ``config.yaml``."""

    search: SearchConfig = Field(default_factory=SearchConfig)
    defaults: DefaultsConfig = Field(default_factory=DefaultsConfig)
    languages: dict[str, str] = Field(
        default_factory=lambda: {"uk": "Українська", "ru": "Русский", "en": "English"}
    )
    fetch: FetchConfig = Field(default_factory=FetchConfig)
    extract: ExtractConfig = Field(default_factory=ExtractConfig)
    rank: RankConfig = Field(default_factory=RankConfig)
    save: SaveConfig = Field(default_factory=SaveConfig)
    writer: WriterConfig = Field(default_factory=WriterConfig)
    site: SiteConfig = Field(default_factory=SiteConfig)
    query_templates: dict[str, list[str]] = Field(
        default_factory=lambda: {"en": ["{kw}", "{kw} guide", "how to {kw}", "what is {kw}"]}
    )
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)

    @field_validator("query_templates")
    @classmethod
    def _templates_have_kw(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        for lang, templates in v.items():
            for t in templates:
                if "{kw}" not in t:
                    raise ValueError(f"query template {t!r} for {lang!r} must contain {{kw}}")
        return v

    @property
    def output_dir(self) -> Path:
        return _expand(self.defaults.output_dir)

    @property
    def db_path(self) -> Path:
        return _expand(self.database.path)

    @property
    def log_file(self) -> Path:
        return _expand(self.logging.file)


class Secrets(BaseSettings):
    """API keys. Read only from the environment / ``.env``; never stored in DB or logs."""

    model_config = SettingsConfigDict(env_file=ENV_PATH, env_file_encoding="utf-8", extra="ignore")

    brave_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    serpapi_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None  # Claude writer (Write page)
    # Path to the Google service-account JSON key with read access to Search Console.
    gsc_credentials_file: str | None = None
    # OAuth client JSON (Google Cloud → Credentials) for "Sign in with Google" to Search Console.
    gsc_oauth_client_file: str | None = None

    def get(self, provider: str) -> str | None:
        """Return the key for ``provider`` or ``None`` if not configured."""
        value: SecretStr | None = getattr(self, f"{provider}_api_key", None) or getattr(
            self, provider, None
        )
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        return raw or None


def config_path() -> Path:
    return Path(os.environ.get("CONTENTFETCH_CONFIG", DEFAULT_CONFIG_PATH))


def load_config(path: Path | None = None) -> AppConfig:
    """Load and validate ``config.yaml`` (missing file -> defaults)."""
    p = path or config_path()
    data: dict[str, Any] = {}
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    cfg = AppConfig.model_validate(data)
    # Docker: SearXNG is another container, not localhost.
    if url := os.environ.get("CONTENTFETCH_SEARXNG_URL"):
        cfg.search.searxng_url = url
    return cfg


def save_config(cfg: AppConfig, path: Path | None = None) -> None:
    """Write the config back to YAML (used by the Settings page)."""
    p = path or config_path()
    header = (
        "# ContentFetch configuration (saved from the Settings page).\n"
        "# Every option is explained in README.md -> Configuration. Secrets go in .env.\n\n"
    )
    p.write_text(
        header + yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    get_config.cache_clear()


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    """Process-wide cached config. Call ``get_config.cache_clear()`` after edits."""
    return load_config()


def get_secrets() -> Secrets:
    """Fresh read of secrets (cheap; picks up .env edits made in Settings)."""
    return Secrets()


def write_env_key(name: str, value: str, env_path: Path = ENV_PATH) -> None:
    """Set ``NAME=value`` in ``.env``, preserving other lines. Empty value clears the key."""
    name = name.upper()
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    out, found = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == name:
            out.append(f"{name}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{name}={value}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.environ.pop(name, None)
    os.chmod(env_path, 0o600)
