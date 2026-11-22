"""Optional PDF text extraction (``uv sync --extra pdf``)."""

from __future__ import annotations

import io
import logging
from datetime import date

log = logging.getLogger(__name__)


def pdf_available() -> bool:
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return False
    return True


def extract_pdf(body: bytes) -> tuple[str, str, str | None, date | None]:
    """(title, text, author, created date) from a PDF; raises ``ValueError`` if unreadable."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            raise ValueError("encrypted PDF")
        pages = [(p.extract_text() or "").strip() for p in reader.pages[:200]]
    except Exception as e:
        raise ValueError(f"unreadable PDF ({type(e).__name__})") from e
    meta = reader.metadata
    title = (meta.title if meta and meta.title else "") or ""
    author = meta.author if meta and meta.author else None
    created: date | None = None
    if meta is not None:
        try:
            created = meta.creation_date.date() if meta.creation_date else None
        except Exception:
            created = None
    return title.strip(), "\n\n".join(p for p in pages if p), author, created
