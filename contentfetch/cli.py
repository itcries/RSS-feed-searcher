"""Small CLI used by the setup/run scripts: ``python -m contentfetch.cli <command>``."""

from __future__ import annotations

import argparse
import sys

from sqlmodel import delete

from contentfetch.config import get_config
from contentfetch.db.models import PageCache
from contentfetch.db.session import get_engine, session_scope


def cmd_init_db() -> int:
    cfg = get_config()
    get_engine(cfg.db_path)
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Database ready: {cfg.db_path}")
    print(f"Output folder:  {cfg.output_dir}")
    return 0


def cmd_download_model() -> int:
    cfg = get_config()
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        print("sentence-transformers is not installed (BM25-only ranking).")
        return 1
    SentenceTransformer(cfg.rank.embedding_model)
    print(f"Embedding model ready: {cfg.rank.embedding_model}")
    return 0


def cmd_clear_cache() -> int:
    cfg = get_config()
    with session_scope(get_engine(cfg.db_path)) as s:
        s.exec(delete(PageCache))
    print("Page cache cleared.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="contentfetch")
    parser.add_argument("command", choices=["init-db", "download-model", "clear-cache"])
    args = parser.parse_args(argv)
    return {
        "init-db": cmd_init_db,
        "download-model": cmd_download_model,
        "clear-cache": cmd_clear_cache,
    }[args.command]()


if __name__ == "__main__":
    sys.exit(main())
