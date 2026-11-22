"""robots.txt checks with a per-run, per-host cache."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

# (allowed, reason-if-disallowed)
RobotsVerdict = tuple[bool, str | None]


def _exact_agent_match(parser: RobotFileParser) -> RobotFileParser:
    """Make user-agent groups match by exact product token (RFC 9309).

    The stdlib matches by substring, so a group for "Fetch" would wrongly apply to
    "ContentFetch". The ``*`` group lives in ``default_entry`` and is unaffected.
    """
    for entry in getattr(parser, "entries", []):
        agents = [a.lower() for a in entry.useragents]

        def applies_to(useragent: str, _agents: list[str] = agents) -> bool:
            token = useragent.split("/")[0].strip().lower()
            return token in _agents

        entry.applies_to = applies_to
    return parser


class RobotsChecker:
    """Fetches each host's robots.txt once and answers ``can_fetch``.

    Policy: 4xx → everything allowed (no rules); 5xx / network failure → disallowed
    (conservative; the page is skipped with a reason).
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        user_agent: str,
        before_request: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.client = client
        self.agent = user_agent.split("/")[0].strip() or "*"
        self.user_agent = user_agent
        self._before = before_request
        self._parsers: dict[str, RobotFileParser | str] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _load(self, origin: str, host: str) -> RobotFileParser | str:
        if self._before:
            await self._before(host)
        try:
            r = await self.client.get(f"{origin}/robots.txt", timeout=15, follow_redirects=True)
        except httpx.HTTPError as e:
            return f"robots.txt unreachable ({type(e).__name__})"
        rp = RobotFileParser()
        if r.status_code >= 500:
            return f"robots.txt returned HTTP {r.status_code}"
        if r.status_code >= 400:
            rp.parse([])  # no rules → allow all
        else:
            rp.parse(r.text.splitlines())
        return _exact_agent_match(rp)

    async def check(self, url: str) -> RobotsVerdict:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        host = parts.hostname or ""
        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self._parsers:
                self._parsers[origin] = await self._load(origin, host)
        rp = self._parsers[origin]
        if isinstance(rp, str):
            return False, rp
        if rp.can_fetch(self.agent, url):
            return True, None
        return False, "disallowed by robots.txt"

    def crawl_delay(self, url: str) -> float | None:
        """Crawl-delay for our agent on this URL's host, if robots.txt sets one."""
        parts = urlsplit(url)
        rp = self._parsers.get(f"{parts.scheme}://{parts.netloc}")
        if isinstance(rp, RobotFileParser):
            d = rp.crawl_delay(self.agent)
            return float(d) if d is not None else None
        return None
