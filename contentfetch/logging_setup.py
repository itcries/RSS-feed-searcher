"""Structured (JSON-lines) logging to a rotating file, with secret redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler

from contentfetch.config import AppConfig

_SECRET_PATTERNS = [
    re.compile(r"(api_key|apikey|token|key|authorization|x-subscription-token)=([^&\s\"']+)", re.I),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]+"),
]
_configured = False


def redact(text: str) -> str:
    """Mask anything that looks like a credential in a log message."""
    text = _SECRET_PATTERNS[0].sub(lambda m: f"{m.group(1)}=***", text)
    text = _SECRET_PATTERNS[1].sub(lambda m: f"{m.group(1)}***", text)
    return _SECRET_PATTERNS[2].sub("sk-ant-***", text)


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg, plus any ``extra`` fields."""

    _std = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        for k, v in record.__dict__.items():
            if k not in self._std and not k.startswith("_"):
                payload[k] = redact(str(v)) if isinstance(v, str) else v
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(cfg: AppConfig) -> None:
    """Configure root logging once per process."""
    global _configured
    if _configured:
        return
    log_file = cfg.log_file
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_file, maxBytes=cfg.logging.max_bytes, backupCount=cfg.logging.backups, encoding="utf-8"
    )
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.setLevel(cfg.logging.level.upper())
    root.addHandler(handler)
    # Third-party libraries are chatty and may log full URLs with keys.
    for noisy in (
        "httpx", "httpx2", "httpcore", "trafilatura", "htmldate", "urllib3", "filelock",
        "huggingface_hub", "sentence_transformers", "readability", "anthropic",
    ):  # fmt: skip
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True
