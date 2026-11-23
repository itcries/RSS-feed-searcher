"""Polite async page fetcher: robots.txt, rate limits, retries with backoff, size cap, cache."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from contentfetch.config import FetchConfig
from contentfetch.core.fetch.cache import PageCacheStore
from contentfetch.core.fetch.ratelimit import DomainRateLimiter
from contentfetch.core.fetch.robots import RobotsChecker

log = logging.getLogger(__name__)

_RETRY_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRY_AFTER = 60.0
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_PDF_TYPE = "application/pdf"


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int = 0
    content_type: str = ""
    body: bytes = b""
    from_cache: bool = False
    skip_reason: str | None = None  # set when the page must be skipped
    retry_after: float | None = None

    @property
    def ok(self) -> bool:
        return self.skip_reason is None

    @property
    def is_pdf(self) -> bool:
        return self.content_type.startswith(_PDF_TYPE)


def _retry_after(r: httpx.Response) -> float | None:
    v = r.headers.get("retry-after")
    if not v:
        return None
    if re.fullmatch(r"\d+", v.strip()):
        return min(float(v), _MAX_RETRY_AFTER)
    try:
        dt = parsedate_to_datetime(v)
        return max(0.0, min((dt - datetime.now(UTC)).total_seconds(), _MAX_RETRY_AFTER))
    except (TypeError, ValueError):
        return None


def status_reason(code: int) -> str:
    if code in (401, 403):
        return f"access denied (HTTP {code}): login, paywall or bot protection; not bypassed"
    if code in (404, 410):
        return f"page not found (HTTP {code})"
    if code == 451:
        return "unavailable for legal reasons (HTTP 451)"
    if code == 429:
        return "rate limited by site (HTTP 429) after retries"
    if code >= 500:
        return f"server error (HTTP {code}) after retries"
    return f"HTTP {code}"


class Fetcher:
    """Use as ``async with Fetcher(cfg, cache) as f: await f.fetch(url)``."""

    def __init__(
        self,
        cfg: FetchConfig,
        cache: PageCacheStore | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.cfg = cfg
        self.cache = cache
        self._own_client = client is None
        self.client = client or httpx.AsyncClient(
            headers={
                "User-Agent": cfg.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.8,*/*;q=0.5",
                "Accept-Language": "en,uk;q=0.9,*;q=0.5",
            },
            follow_redirects=True,
            timeout=httpx.Timeout(cfg.timeout_seconds),
            limits=httpx.Limits(max_connections=cfg.concurrency * 2),
        )
        self.limiter = DomainRateLimiter(cfg.per_domain_delay_seconds)
        self.robots = RobotsChecker(self.client, cfg.user_agent, self.limiter.wait)
        self.sem = asyncio.Semaphore(cfg.concurrency)
        # Extra content types to accept (the site indexer adds XML/text for sitemaps).
        self.accept_extra: tuple[str, ...] = ()

    async def __aenter__(self) -> Fetcher:
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._own_client:
            await self.client.aclose()

    def _accepts(self, content_type: str) -> bool:
        ct = content_type.lower()
        if ct.startswith(_HTML_TYPES) or ct == "":
            return True
        if self.accept_extra and ct.startswith(self.accept_extra):
            return True
        return self.cfg.enable_pdf and ct.startswith(_PDF_TYPE)

    async def fetch(self, url: str) -> FetchResult:
        """Fetch ``url``. Never raises for network/HTTP problems; sets ``skip_reason`` instead."""
        if self.cache:
            hit = self.cache.get(url)
            if hit is not None:
                return FetchResult(
                    url, hit.final_url, hit.status_code, hit.content_type, hit.body, True
                )

        host = urlsplit(url).hostname or ""
        if self.cfg.respect_robots:
            allowed, reason = await self.robots.check(url)
            if not allowed:
                return FetchResult(url, url, skip_reason=reason)
        crawl_delay = self.robots.crawl_delay(url) if self.cfg.respect_robots else None
        if crawl_delay is not None:
            crawl_delay = min(crawl_delay, 30.0)

        async with self.sem:
            result = await self._fetch_with_retries(url, host, crawl_delay)
        if result.ok and self.cache:
            self.cache.put(
                url, result.final_url, result.status_code, result.content_type, result.body
            )
        return result

    async def _fetch_with_retries(self, url: str, host: str, delay: float | None) -> FetchResult:
        attempts = self.cfg.retries + 1
        last = FetchResult(url, url, skip_reason="not fetched")
        for attempt in range(attempts):
            await self.limiter.wait(host, delay)
            wait: float | None = None
            try:
                last = await self._fetch_once(url)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                last = FetchResult(
                    url, url, skip_reason=f"network error ({type(e).__name__}) after retries"
                )
            except httpx.TooManyRedirects:
                return FetchResult(url, url, skip_reason="too many redirects")
            except httpx.HTTPError as e:
                return FetchResult(url, url, skip_reason=f"request failed ({type(e).__name__})")
            else:
                if last.status_code not in _RETRY_STATUS:
                    return last
                wait = last.retry_after
            if attempt < attempts - 1:
                backoff = wait if wait is not None else self.cfg.backoff_seconds * (2**attempt)
                log.info("retrying", extra={"url": url, "attempt": attempt + 1, "wait": backoff})
                await asyncio.sleep(backoff)
        return last

    async def _fetch_once(self, url: str) -> FetchResult:
        async with self.client.stream("GET", url) as r:
            final = str(r.url)
            ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
            if r.status_code != 200:
                return FetchResult(
                    url,
                    final,
                    r.status_code,
                    ctype,
                    skip_reason=status_reason(r.status_code),
                    retry_after=_retry_after(r),
                )
            if not self._accepts(ctype):
                return FetchResult(
                    url, final, 200, ctype, skip_reason=f"non-HTML content ({ctype})"
                )
            declared = r.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.cfg.max_page_bytes:
                return FetchResult(url, final, 200, ctype, skip_reason="page too large")
            chunks: list[bytes] = []
            size = 0
            async for chunk in r.aiter_bytes():
                size += len(chunk)
                if size > self.cfg.max_page_bytes:
                    return FetchResult(url, final, 200, ctype, skip_reason="page too large")
                chunks.append(chunk)
            return FetchResult(url, final, 200, ctype or "text/html", b"".join(chunks))
