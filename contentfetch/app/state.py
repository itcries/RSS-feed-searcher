"""Process-wide app state shared by all Streamlit pages (engine, worker)."""

from __future__ import annotations

import streamlit as st
from sqlalchemy.engine import Engine

from contentfetch.config import get_config
from contentfetch.db.session import get_engine
from contentfetch.logging_setup import setup_logging


@st.cache_resource
def _engine() -> Engine:
    cfg = get_config()
    setup_logging(cfg)
    return get_engine(cfg.db_path)


def engine() -> Engine:
    """Shared SQLAlchemy engine."""
    return _engine()


def bootstrap() -> None:
    """Called once per page run: ensures DB + background worker exist."""
    engine()
