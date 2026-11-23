"""Process-wide app state shared by all Streamlit pages (engine, background worker)."""

from __future__ import annotations

import streamlit as st
from sqlalchemy.engine import Engine

from contentfetch.config import get_config
from contentfetch.core.jobs.queue import Worker, lock_path
from contentfetch.db.session import get_engine
from contentfetch.logging_setup import setup_logging


@st.cache_resource
def _engine() -> Engine:
    cfg = get_config()
    setup_logging(cfg)
    return get_engine(cfg.db_path)


@st.cache_resource
def _worker() -> Worker:
    """One worker thread per Streamlit server process; resumes interrupted jobs on start."""
    return Worker(_engine(), lock=lock_path(get_config())).start()


def engine() -> Engine:
    """Shared SQLAlchemy engine."""
    return _engine()


def worker() -> Worker:
    return _worker()


def bootstrap() -> None:
    """Called on every page run: ensures the DB and the background worker exist."""
    engine()
    w = worker()
    if not w.alive:  # thread died unexpectedly: start a fresh one
        _worker.clear()
        worker()
