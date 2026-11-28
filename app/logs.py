"""Structured JSON logging with a per-request id and secret redaction."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

REDACTED = "[REDACTED]"
_SECRET_NAME = r"(?:authorization|token|api[-_]?key|secret|password|cookie)"
# Anchored at the end so counters such as `prompt_tokens` stay readable.
_SECRET_FIELD = re.compile(_SECRET_NAME + r"$", re.IGNORECASE)
_SECRET_TEXT = [
    # name=value, name: value, 'name': 'Bearer value'
    (
        re.compile(
            rf"({_SECRET_NAME}[\"']?\s*[:=]\s*)"
            r"(?:\"[^\"]*\"|'[^']*'|(?:(?:bearer|basic|token)\s+)?[^\s,;&\"'}\]]+)",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
    (re.compile(r"\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), rf"\1{REDACTED}"),
    # Bare tokens by prefix: GitHub, OpenAI/OpenRouter, Groq.
    (re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-|gsk_)[A-Za-z0-9_-]{8,}"), REDACTED),
]
_STANDARD_ATTRS = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


# Replace anything that looks like a secret inside a string.
def redact_text(text: str) -> str:
    for pattern, replacement in _SECRET_TEXT:
        text = pattern.sub(replacement, text)
    return text


# Do the same through dicts and lists, also hiding fields with secret names.
def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: REDACTED if _SECRET_FIELD.search(str(k)) else redact(v) for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact_text(str(value))


# Cleans every log record before it is written.
class RedactionFilter(logging.Filter):
    # Clean the message and any extra fields; always keeps the record.
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, dict):
            record.args = redact(record.args)
        record.msg = redact_text(record.getMessage())
        record.args = None
        for key in set(record.__dict__) - _STANDARD_ATTRS:
            record.__dict__[key] = redact({key: record.__dict__[key]})[key]
        return True


# Writes each log record as one line of JSON.
class JsonFormatter(logging.Formatter):
    # Build that line, including the request id and any error trace.
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        # color_message is uvicorn's ANSI duplicate of the message.
        for key in set(record.__dict__) - _STANDARD_ATTRS - {"color_message"}:
            entry[key] = record.__dict__[key]
        if record.exc_info:
            entry["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(entry, default=str)


class _AppHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Marker class so reconfiguring replaces only our own handler."""


# Set up JSON logging with redaction, for our code and the server's.
def configure_logging(level: str) -> None:
    handler = _AppHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    root = logging.getLogger()
    root.handlers = [h for h in root.handlers if not isinstance(h, _AppHandler)] + [handler]
    root.setLevel(level.upper())
    # Route uvicorn's logs through our handler so they are redacted too.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
    # At DEBUG these libraries log request bodies and headers: prompts and keys.
    for name in ("openai", "httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # The request middleware already logs one line per request, without the query string.
    logging.getLogger("uvicorn.access").disabled = True
