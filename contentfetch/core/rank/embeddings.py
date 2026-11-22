"""Local multilingual sentence embeddings (sentence-transformers, CPU / Apple Silicon)."""

from __future__ import annotations

import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

_lock = threading.Lock()
_models: dict[str, Any] = {}
_failed: set[str] = set()


def embeddings_installed() -> bool:
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        return False
    return True


def get_model(name: str) -> Any | None:
    """Load (once) and return the model, or ``None`` if unavailable."""
    with _lock:
        if name in _models:
            return _models[name]
        if name in _failed:
            return None
        try:
            from sentence_transformers import SentenceTransformer

            device = "cpu"
            try:
                import torch

                if torch.backends.mps.is_available():
                    device = "mps"
            except Exception:
                pass
            try:  # use the downloaded copy without contacting huggingface.co
                model = SentenceTransformer(name, device=device, local_files_only=True)
            except Exception:
                model = SentenceTransformer(name, device=device)  # first run: download
        except Exception as e:
            log.warning("embedding model unavailable; BM25-only ranking", extra={"error": str(e)})
            _failed.add(name)
            return None
        _models[name] = model
        return model


def cosine_scores(model: Any, query: str, docs: list[list[str]]) -> list[float]:
    """For each doc (a list of text chunks), the best cosine similarity to ``query``."""
    import numpy as np

    flat = [c for chunks in docs for c in chunks]
    if not flat:
        return [0.0] * len(docs)
    q = model.encode([query], normalize_embeddings=True, show_progress_bar=False)
    m = model.encode(flat, normalize_embeddings=True, batch_size=32, show_progress_bar=False)
    sims = (m @ q[0]).tolist()
    out: list[float] = []
    i = 0
    for chunks in docs:
        n = len(chunks)
        part = sims[i : i + n]
        i += n
        if not part:
            out.append(0.0)
            continue
        # Lead (title + intro) matters most; also reward the best-matching section.
        out.append(float(0.5 * part[0] + 0.5 * max(part)))
    return [float(np.clip(x, -1.0, 1.0)) for x in out]
