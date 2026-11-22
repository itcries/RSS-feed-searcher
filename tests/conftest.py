from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine

from contentfetch.config import AppConfig
from contentfetch.db.session import dispose_engine, get_engine

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def cfg(tmp_path: Path) -> AppConfig:
    """Config with everything pointed at a temp dir and politeness delays off."""
    c = AppConfig()
    c.defaults.output_dir = str(tmp_path / "output")
    c.database.path = str(tmp_path / "test.db")
    c.logging.file = str(tmp_path / "logs" / "test.log")
    c.fetch.per_domain_delay_seconds = 0
    c.fetch.backoff_seconds = 0
    c.rank.use_embeddings = False
    return c


@pytest.fixture
def engine(cfg: AppConfig) -> Iterator[Engine]:
    eng = get_engine(cfg.db_path)
    yield eng
    dispose_engine(cfg.db_path)


def fixture_html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")
