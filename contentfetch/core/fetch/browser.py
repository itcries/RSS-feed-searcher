"""Optional Playwright rendering for JavaScript-heavy pages.

Install: ``uv sync --extra browser && uv run playwright install chromium``.
Only used when ``fetch.use_playwright`` is on and plain HTML extraction came up short.
Robots.txt was already checked by the fetcher for the same URL.
"""

from __future__ import annotations

import logging

from contentfetch.config import FetchConfig
from contentfetch.core.extract.checks import challenge_reason

log = logging.getLogger(__name__)


def playwright_available() -> bool:
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        return False
    return True


async def render_page(url: str, cfg: FetchConfig) -> str | None:
    """Return the rendered HTML, or ``None`` if Playwright is missing or rendering failed.

    Challenge/CAPTCHA pages are returned as ``None``: we never try to get past them.
    """
    if not playwright_available():
        log.warning("use_playwright is on but Playwright is not installed")
        return None
    from playwright.async_api import async_playwright

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page(user_agent=cfg.user_agent)
                await page.goto(url, timeout=cfg.timeout_seconds * 1000, wait_until="networkidle")
                html = await page.content()
            finally:
                await browser.close()
    except Exception as e:
        log.info("playwright render failed", extra={"url": url, "error": type(e).__name__})
        return None
    if challenge_reason(html):
        return None
    return html
