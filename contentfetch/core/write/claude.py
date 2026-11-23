"""Claude API writer. The key comes only from .env (ANTHROPIC_API_KEY); nothing is logged."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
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


def estimate_tokens(text: str) -> int:
    """Rough count for Cyrillic-heavy text (about 2.5 characters per token)."""
    return int(len(text) / 2.5) + 1


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    _, pin, pout = MODELS.get(model, ("", 4.0, 20.0))
    return round((input_tokens * pin + output_tokens * pout) / 1_000_000, 4)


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
    ) -> None:
        self.client = client
        self.kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": effort},
        }
        if model in _FALLBACK_MODELS:
            self.kwargs["betas"] = [_FALLBACK_BETA]
            self.kwargs["fallbacks"] = "default"
        self.result: WriteResult | None = None

    def __iter__(self) -> Iterator[str]:
        model = self.kwargs["model"]
        try:
            with self.client.beta.messages.stream(**self.kwargs) as stream:
                yield from stream.text_stream
                final = stream.get_final_message()
        except anthropic.APIError as e:
            raise _friendly(e) from e
        if final.stop_reason == "refusal":
            raise WriterError(
                "Claude declined to write this article. Try other sources or instructions."
            )
        text = "".join(b.text for b in final.content if b.type == "text").strip()
        usage = final.usage
        self.result = WriteResult(
            text=text,
            model=final.model or model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost_usd(model, usage.input_tokens, usage.output_tokens),
            truncated=final.stop_reason == "max_tokens",
        )
        log.info(
            "article written",
            extra={"model": self.result.model, "input_tokens": usage.input_tokens,
                   "output_tokens": usage.output_tokens},
        )  # fmt: skip
