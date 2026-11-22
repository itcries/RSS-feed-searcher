from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlmodel import Session

from contentfetch.config import (
    DEFAULT_CONFIG_PATH,
    AppConfig,
    Secrets,
    load_config,
    save_config,
    write_env_key,
)
from contentfetch.db.models import Article, Candidate, Search
from contentfetch.logging_setup import JsonFormatter, redact


def test_repo_config_yaml_is_valid() -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert cfg.search.provider == "searxng"
    assert "uk" in cfg.languages and "uk" in cfg.query_templates
    assert cfg.defaults.max_articles == 20
    assert cfg.defaults.min_words == 300


def test_config_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "c.yaml"
    cfg = AppConfig()
    cfg.defaults.max_articles = 7
    save_config(cfg, p)
    assert load_config(p).defaults.max_articles == 7


def test_config_rejects_bad_template() -> None:
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"query_templates": {"en": ["no placeholder"]}})


def test_env_key_write_and_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nBRAVE_API_KEY=\n")
    write_env_key("brave_api_key", "abc123", env)
    content = env.read_text()
    assert "BRAVE_API_KEY=abc123" in content and "OTHER=1" in content
    assert oct(env.stat().st_mode)[-3:] == "600"
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    s = Secrets(_env_file=env)  # type: ignore[call-arg]
    assert s.get("brave") == "abc123"
    assert s.get("tavily") is None
    assert "abc123" not in repr(s)  # SecretStr never prints


def test_db_tables_and_fts(engine) -> None:
    with Session(engine) as s:
        search = Search(primary_keyword="coffee")
        s.add(search)
        s.commit()
        cand = Candidate(search_id=search.id, url="https://a.com/x", normalized_url="a.com/x")
        s.add(cand)
        s.commit()
        s.add(
            Article(
                search_id=search.id,
                candidate_id=cand.id,
                url="https://a.com/x",
                final_url="https://a.com/x",
                title="Кава та здоров'я",
                text="Дослідження показують користь кави для серця.",
            )
        )
        s.commit()
        rows = s.connection().execute(
            text("SELECT rowid FROM article_fts WHERE article_fts MATCH :q"), {"q": "серця"}
        )
        assert len(list(rows)) == 1


def test_log_redaction() -> None:
    assert "secret" not in redact("GET /search?q=x&api_key=secret&n=1")
    assert "tok123" not in redact("Authorization: Bearer tok123")
    rec = logging.LogRecord("x", logging.INFO, "", 0, "url %s", ("https://h/?token=zzz",), None)
    out = json.loads(JsonFormatter().format(rec))
    assert "zzz" not in out["msg"] and out["level"] == "INFO"
