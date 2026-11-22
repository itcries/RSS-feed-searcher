"""Per-domain politeness delay."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict


class DomainRateLimiter:
    """Ensures at least ``delay`` seconds between request *starts* to the same host."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last: dict[str, float] = {}

    async def wait(self, host: str, delay: float | None = None) -> None:
        """Wait for this host's turn. ``delay`` overrides the default (e.g. robots Crawl-delay)."""
        gap = self.delay if delay is None else max(self.delay, delay)
        if gap <= 0:
            return
        async with self._locks[host]:
            now = time.monotonic()
            last = self._last.get(host)
            if last is not None and now - last < gap:
                await asyncio.sleep(gap - (now - last))
            self._last[host] = time.monotonic()
