"""Structured logging (JSON lines or key=value) using the stdlib logging module."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

_RESERVED_ATTRS = set(
    vars(logging.LogRecord("portal_pipeline", logging.INFO, __file__, 0, "", (), None)).keys()
) | {"message", "asctime", "taskName"}


def _utc_timestamp(record: logging.LogRecord) -> str:
    return (
        datetime.fromtimestamp(record.created, tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.__dict__.items()
        if key not in _RESERVED_ATTRS and not key.startswith("_")
    }


class JsonFormatter(logging.Formatter):
    """Format each log record as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _utc_timestamp(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(_extra_fields(record))
        if record.exc_info:
            payload["traceback"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True)


class KeyValueFormatter(logging.Formatter):
    """Human-readable single-line log format with key=value extras."""

    def format(self, record: logging.LogRecord) -> str:
        parts = [
            _utc_timestamp(record),
            record.levelname,
            record.name,
            record.getMessage(),
        ]
        for key, value in _extra_fields(record).items():
            text = str(value)
            if any(char.isspace() or char in '"=' for char in text):
                text = json.dumps(text, ensure_ascii=False)
            parts.append(f"{key}={text}")
        line = " ".join(parts)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def configure_logging(
    level: int = logging.INFO,
    log_format: str = "text",
    stream: TextIO | None = None,
) -> logging.Handler:
    """Configure the root logger for CLI use and return the installed handler."""
    if log_format not in {"text", "json"}:
        raise ValueError(f"unsupported log format: {log_format!r}")

    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, "_portal_pipeline_handler", False):
            root.removeHandler(existing)

    handler = logging.StreamHandler(stream or sys.stderr)
    handler._portal_pipeline_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if log_format == "json" else KeyValueFormatter())
    root.addHandler(handler)
    root.setLevel(level)

    # Avoid noisy httpx request logs (which include full URLs) in normal runs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return handler
