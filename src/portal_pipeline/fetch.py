"""Fetching the Edwoca export over HTTP(S) or from a local file."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .config import ConfigError, SourceConfig, resolve_token

logger = logging.getLogger(__name__)

TRANSIENT_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0


class FetchError(RuntimeError):
    """Raised when the export payload cannot be retrieved."""


@dataclass(frozen=True)
class FetchResult:
    data: bytes
    source_url: str


def redact_url(url: str) -> str:
    """Remove credentials and query values before a URL is logged."""
    parts = urlsplit(url)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    query = "REDACTED" if parts.query else ""
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def _redact_text(text: str, url: str) -> str:
    if not url:
        return text
    return text.replace(url, redact_url(url))


def _retry_delay(response: httpx.Response, retry_index: int, base_seconds: float) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after is not None:
        try:
            seconds = float(retry_after)
        except ValueError:
            seconds = None
        if seconds is not None and seconds >= 0:
            return min(seconds, MAX_RETRY_AFTER_SECONDS)
    return base_seconds * (2**retry_index)


def fetch_url(
    url: str,
    *,
    timeout_seconds: float = 30.0,
    max_retries: int = 3,
    backoff_seconds: float = 0.5,
    token: str | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> bytes:
    """Fetch *url* with bounded retries and exponential backoff.

    Retries only transient failures (network/timeout errors and HTTP
    408/425/429/5xx). The bearer token is never logged.
    """
    safe_url = redact_url(url)
    headers: dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    attempts = max_retries + 1
    owns_client = client is None
    http_client = client or httpx.Client(timeout=timeout_seconds, follow_redirects=False)
    try:
        for attempt in range(1, attempts + 1):
            try:
                response = http_client.get(url, headers=headers, timeout=timeout_seconds)
            except httpx.HTTPError as exc:
                detail = _redact_text(f"{type(exc).__name__}: {exc}", url)
                if attempt < attempts:
                    delay = backoff_seconds * (2 ** (attempt - 1))
                    logger.warning(
                        "Transient network error while fetching export; retrying",
                        extra={
                            "url": safe_url,
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "retry_in_seconds": delay,
                            "error": detail,
                        },
                    )
                    sleep(delay)
                    continue
                raise FetchError(
                    f"request to {safe_url} failed after {attempt} attempt(s): {detail}"
                ) from exc

            status = response.status_code
            if status == 200:
                data = response.content
                if not data or not data.strip():
                    raise FetchError(f"empty response body from {safe_url}")
                logger.info(
                    "Fetched export payload",
                    extra={"url": safe_url, "bytes": len(data), "attempt": attempt},
                )
                return data

            if status in TRANSIENT_STATUS_CODES and attempt < attempts:
                delay = _retry_delay(response, attempt - 1, backoff_seconds)
                logger.warning(
                    "Transient HTTP error while fetching export; retrying",
                    extra={
                        "url": safe_url,
                        "status": status,
                        "attempt": attempt,
                        "max_attempts": attempts,
                        "retry_in_seconds": delay,
                    },
                )
                sleep(delay)
                continue

            if status in TRANSIENT_STATUS_CODES:
                raise FetchError(
                    f"HTTP {status} from {safe_url} after {attempt} attempt(s)"
                )
            raise FetchError(f"HTTP {status} from {safe_url}")
    finally:
        if owns_client:
            http_client.close()

    raise FetchError(f"request to {safe_url} failed without a result")  # pragma: no cover


def fetch_file(path: Path | str) -> bytes:
    """Read a local export file (development/tests)."""
    file_path = Path(path)
    if not file_path.exists():
        raise FetchError(f"source file not found: {file_path}")
    if not file_path.is_file():
        raise FetchError(f"source path is not a regular file: {file_path}")
    try:
        data = file_path.read_bytes()
    except OSError as exc:
        raise FetchError(f"cannot read source file {file_path}: {exc}") from exc
    if not data or not data.strip():
        raise FetchError(f"source file is empty: {file_path}")
    return data


def fetch_source(
    source: SourceConfig,
    *,
    token: str | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    environ: Any = None,
) -> FetchResult:
    """Fetch from the configured HTTP URL or local file."""
    if source.file is not None:
        data = fetch_file(source.file)
        return FetchResult(data=data, source_url=source.description_url)
    if source.url is not None:
        if token is None and source.token_env is not None:
            token = resolve_token(source.token_env, environ)
        data = fetch_url(
            source.url,
            timeout_seconds=source.timeout_seconds,
            max_retries=source.max_retries,
            backoff_seconds=source.backoff_seconds,
            token=token,
            client=client,
            sleep=sleep,
        )
        return FetchResult(data=data, source_url=source.url)
    raise ConfigError("missing source: configure [source].url or [source].file")
