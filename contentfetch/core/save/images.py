"""Optional image download (``save.download_images``): store images next to the article."""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

_MD_IMG = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/avif": ".avif",
}
MAX_IMAGES = 30
MAX_BYTES = 8_000_000


def image_urls(markdown: str) -> list[str]:
    return list(dict.fromkeys(m.group(2) for m in _MD_IMG.finditer(markdown)))


def download_images(
    urls: list[str], folder: Path, user_agent: str, timeout: float = 20
) -> dict[str, Path]:
    """Download up to ``MAX_IMAGES`` images into ``folder``. Returns {url: local path}.

    Failures are logged and skipped; the article keeps the remote URL for those.
    """
    out: dict[str, Path] = {}
    if not urls:
        return out
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(
        headers={"User-Agent": user_agent}, follow_redirects=True, timeout=timeout
    ) as client:
        for url in urls[:MAX_IMAGES]:
            try:
                with client.stream("GET", url) as r:
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    if r.status_code != 200 or ctype not in _EXT:
                        continue
                    data = b""
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > MAX_BYTES:
                            raise ValueError("image too large")
            except (httpx.HTTPError, ValueError) as e:
                log.info("image skipped", extra={"url": url, "error": type(e).__name__})
                continue
            stem = Path(urlsplit(url).path).stem[:40] or "image"
            stem = re.sub(r"[^A-Za-z0-9_-]+", "-", stem).strip("-") or "image"
            digest = hashlib.sha1(url.encode()).hexdigest()[:8]
            path = folder / f"{stem}-{digest}{_EXT[ctype]}"
            if not path.exists():
                path.write_bytes(data)
            out[url] = path
    return out


def rewrite(content: str, mapping: dict[str, Path], base: Path) -> str:
    """Replace remote image URLs with paths relative to ``base`` (the file's folder)."""
    for url, path in mapping.items():
        content = content.replace(url, str(path.relative_to(base)))
    return content
