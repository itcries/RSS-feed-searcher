"""Claude API writer. The key comes only from .env (ANTHROPIC_API_KEY); nothing is logged."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import anthropic

log = logging.getLogger(__name__)

# (label, input $ / 1M tokens, output $ / 1M tokens)
MODELS: dict[str, tuple[str, float, float]] = {
    "claude-opus-5-5": ("Claude Opus 5.5 (best quality)", 4.0, 20.0),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5 (cheaper, very good)", 2.0, 10.0),
    "claude-haiku-5-5": ("Claude Haiku 5.5 (cheapest, simpler texts)", 0.1, 0.5),
}
# Models that support the server-side fallback when a request is declined.
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEB_SEARCH_USD = 0.01  # per search ($10 per 1,000)
CACHE_WRITE = 1.25  # × input price (5-minute cache)
# Cache reads, × input price.
CACHE_READ = {"claude-opus-5-5": 0.05, "claude-sonnet-5-5": 0.05, "claude-haiku-5-5": 0.1}
_MAX_RESUMES = 4  # pause_turn continuations during long research


class WriterError(Exception):
    """A problem the user can act on (shown as-is on the Write page)."""


@dataclass
class WriteResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    truncated: bool
    searches: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    search_queries: list[str] = field(default_factory=list)
    # Pages Claude cited (or, if none cited, found) during research: {"url", "title"}
    found_pages: list[dict[str, str]] = field(default_factory=list)


def estimate_tokens(text: str) -> int:
    """Rough count for Cyrillic-heavy text (about 2.5 characters per token)."""
    return int(len(text) / 2.5) + 1


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    searches: int = 0,
    cache_write: int = 0,
    cache_read: int = 0,
) -> float:
    """Price of a request. ``input_tokens`` are the uncached ones (as the API reports)."""
    _, pin, pout = MODELS.get(model, ("", 4.0, 20.0))
    read = CACHE_READ.get(model, 0.1)
    tokens = (
        input_tokens * pin
        + cache_write * pin * CACHE_WRITE
        + cache_read * pin * read
        + output_tokens * pout
    ) / 1_000_000
    return round(tokens + searches * WEB_SEARCH_USD, 4)


def web_search_tool(max_uses: int) -> dict[str, Any]:
    return {
        "type": "web_search_20260209",
        "name": "web_search",
        "max_uses": max_uses,
        # No user_location: the API rejects country "UA". The prompt asks for Ukrainian
        # searches and Ukrainian sources instead.
    }


def _blocked_zone(url: str) -> bool:
    host = url.split("//", 1)[-1].split("/", 1)[0].lower()
    return host.endswith((".ru", ".su"))


def make_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=900)


def _friendly(e: Exception) -> WriterError:
    if isinstance(e, anthropic.AuthenticationError):
        return WriterError("The Claude API key was rejected. Check it in Settings → Writing.")
    if isinstance(e, anthropic.PermissionDeniedError):
        return WriterError("This API key isn't allowed to use that model.")
    if isinstance(e, anthropic.NotFoundError):
        return WriterError("Model not found. Pick another model in Settings → Writing.")
    if isinstance(e, anthropic.RateLimitError):
        return WriterError("Claude rate limit reached. Wait a minute and try again.")
    if isinstance(e, anthropic.BadRequestError):
        msg = getattr(e, "message", str(e))
        if "credit" in msg.lower() or "billing" in msg.lower():
            return WriterError(
                "Your Anthropic account has no credit left. Add credits at "
                "console.anthropic.com → Billing."
            )
        return WriterError(f"Claude rejected the request: {msg}")
    if isinstance(e, anthropic.APIStatusError):
        return WriterError(f"Claude is unavailable right now (HTTP {e.status_code}). Try again.")
    if isinstance(e, anthropic.APIConnectionError):
        return WriterError("Can't reach the Claude API. Check the internet connection.")
    return WriterError(str(e))


class ArticleStream:
    """Iterate to get text as Claude writes it; ``result`` is set when the stream ends."""

    def __init__(
        self,
        client: Any,
        *,
        model: str,
        effort: str,
        max_tokens: int,
        system: str,
        user: str,
        research: bool = False,
        max_searches: int = 5,
    ) -> None:
        self.client = client
        self.user = user
        self.kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "output_config": {"effort": effort},
        }
        if research:
            self.kwargs["tools"] = [web_search_tool(max_searches)]
            # Research re-reads the sources in every round; cached reads cost 5-10 % of
            # the input price. (A single-round request would only pay the 1.25× write.)
            self.kwargs["cache_control"] = {"type": "ephemeral"}
        if model in _FALLBACK_MODELS:
            self.kwargs["betas"] = [_FALLBACK_BETA]
            self.kwargs["fallbacks"] = "default"
        self.result: WriteResult | None = None

    def __iter__(self) -> Iterator[str]:
        model = self.kwargs["model"]
        messages: list[dict[str, Any]] = [{"role": "user", "content": self.user}]
        blocks: list[Any] = []
        in_tok = out_tok = searches = c_write = c_read = 0
        final: Any = None
        try:
            for _ in range(_MAX_RESUMES + 1):
                with self.client.beta.messages.stream(messages=messages, **self.kwargs) as stream:
                    for event in stream:
                        kind = getattr(event, "type", "")
                        if kind == "content_block_start":
                            if getattr(event.content_block, "type", "") == "server_tool_use":
                                yield "\n\n🔎 *Searching the web…*\n\n"
                        elif kind == "content_block_delta":
                            delta = event.delta
                            if getattr(delta, "type", "") == "text_delta":
                                yield delta.text
                    final = stream.get_final_message()
                blocks.extend(final.content)
                in_tok += final.usage.input_tokens
                out_tok += final.usage.output_tokens
                c_write += int(getattr(final.usage, "cache_creation_input_tokens", 0) or 0)
                c_read += int(getattr(final.usage, "cache_read_input_tokens", 0) or 0)
                stu = getattr(final.usage, "server_tool_use", None)
                searches += int(getattr(stu, "web_search_requests", 0) or 0)
                if final.stop_reason != "pause_turn":
                    break
                # Long research paused server-side: send the turn back and let it resume.
                messages = [
                    {"role": "user", "content": self.user},
                    {"role": "assistant", "content": list(blocks)},
                ]
        except anthropic.APIError as e:
            raise _friendly(e) from e
        if final is None:
            raise WriterError("Claude returned nothing. Try again.")
        if final.stop_reason == "refusal":
            raise WriterError(
                "Claude declined to write this article. Try other sources or instructions."
            )
        text = "".join(b.text for b in blocks if getattr(b, "type", "") == "text").strip()
        queries, pages = _research_trace(blocks)
        self.result = WriteResult(
            text=text,
            model=final.model or model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost_usd(model, in_tok, out_tok, searches, c_write, c_read),
            truncated=final.stop_reason == "max_tokens",
            searches=searches,
            cache_write_tokens=c_write,
            cache_read_tokens=c_read,
            search_queries=queries,
            found_pages=pages,
        )
        log.info(
            "article written",
            extra={"model": self.result.model, "input_tokens": in_tok,
                   "cache_write": c_write, "cache_read": c_read,
                   "output_tokens": out_tok, "searches": searches},
        )  # fmt: skip


def _research_trace(blocks: list[Any]) -> tuple[list[str], list[dict[str, str]]]:
    """Search queries Claude ran, and the pages it cited (else all pages it found)."""
    queries: list[str] = []
    cited: dict[str, str] = {}
    found: dict[str, str] = {}
    for b in blocks:
        kind = getattr(b, "type", "")
        if kind == "server_tool_use" and getattr(b, "name", "") == "web_search":
            q = (getattr(b, "input", None) or {}).get("query")
            if q:
                queries.append(str(q))
        elif kind == "web_search_tool_result" and isinstance(getattr(b, "content", None), list):
            for r in b.content:
                url = getattr(r, "url", "")
                if url and not _blocked_zone(url):
                    found.setdefault(url, getattr(r, "title", "") or url)
        elif kind == "text":
            for c in getattr(b, "citations", None) or []:
                url = getattr(c, "url", "")
                if url and not _blocked_zone(url):
                    cited.setdefault(url, getattr(c, "title", "") or url)
    pages = cited or found
    return queries, [{"url": u, "title": t} for u, t in pages.items()]
