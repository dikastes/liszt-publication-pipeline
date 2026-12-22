from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from portal_pipeline.config import ConfigError, SourceConfig
from portal_pipeline.fetch import (
    FetchError,
    fetch_file,
    fetch_source,
    fetch_url,
    redact_url,
)

BODY = b'{"schema_version": 2}'


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_url_success() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=BODY)

    with _client(handler) as client:
        data = fetch_url("https://example.test/statistics.json", client=client)

    assert data == BODY
    assert len(requests) == 1
    assert "Authorization" not in requests[0].headers


def test_fetch_url_sends_bearer_token_without_logging_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    requests: list[httpx.Request] = []
    token = "s3cr3t-token-value"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=BODY)

    with caplog.at_level(logging.DEBUG, logger="portal_pipeline.fetch"):
        with _client(handler) as client:
            fetch_url(
                "https://example.test/statistics.json",
                token=token,
                client=client,
            )

    assert requests[0].headers["Authorization"] == f"Bearer {token}"
    log_text = "\n".join(record.getMessage() + str(record.__dict__) for record in caplog.records)
    assert token not in log_text


def test_fetch_url_retries_transient_status_with_exponential_backoff() -> None:
    statuses = [503, 502, 200]
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(statuses[len(requests) - 1], content=BODY)

    with _client(handler) as client:
        data = fetch_url(
            "https://example.test/statistics.json",
            max_retries=3,
            backoff_seconds=0.5,
            client=client,
            sleep=sleeps.append,
        )

    assert data == BODY
    assert len(requests) == 3
    assert sleeps == [0.5, 1.0]


def test_fetch_url_honours_retry_after_header() -> None:
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "2"}, content=b"slow down"),
            httpx.Response(200, content=BODY),
        ]
    )
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return next(responses)

    with _client(handler) as client:
        assert (
            fetch_url(
                "https://example.test/statistics.json",
                backoff_seconds=0.1,
                client=client,
                sleep=sleeps.append,
            )
            == BODY
        )
    assert sleeps == [2.0]


def test_fetch_url_caps_retry_after() -> None:
    responses = iter(
        [
            httpx.Response(503, headers={"Retry-After": "999"}, content=b"busy"),
            httpx.Response(200, content=BODY),
        ]
    )
    sleeps: list[float] = []

    with _client(lambda request: next(responses)) as client:
        fetch_url(
            "https://example.test/statistics.json",
            backoff_seconds=0.1,
            client=client,
            sleep=sleeps.append,
        )
    assert sleeps == [60.0]


def test_fetch_url_gives_up_after_max_retries() -> None:
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503, content=b"unavailable")

    with _client(handler) as client:
        with pytest.raises(FetchError) as excinfo:
            fetch_url(
                "https://example.test/statistics.json",
                max_retries=2,
                backoff_seconds=0.25,
                client=client,
                sleep=sleeps.append,
            )

    assert len(requests) == 3
    assert sleeps == [0.25, 0.5]
    assert "HTTP 503" in str(excinfo.value)
    assert "after 3 attempt" in str(excinfo.value)


def test_fetch_url_does_not_retry_non_transient_http_error() -> None:
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(404, content=b"not found")

    with _client(handler) as client:
        with pytest.raises(FetchError) as excinfo:
            fetch_url(
                "https://example.test/statistics.json",
                max_retries=3,
                client=client,
                sleep=sleeps.append,
            )

    assert len(requests) == 1
    assert sleeps == []
    assert "HTTP 404" in str(excinfo.value)


def test_fetch_url_retries_timeout_exception() -> None:
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, content=BODY)

    with _client(handler) as client:
        data = fetch_url(
            "https://example.test/statistics.json",
            max_retries=2,
            backoff_seconds=0.1,
            client=client,
            sleep=sleeps.append,
        )

    assert data == BODY
    assert len(requests) == 3
    assert sleeps == [0.1, 0.2]


def test_fetch_url_reports_connect_error_after_retries() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ConnectError("connection refused", request=request)

    with _client(handler) as client:
        with pytest.raises(FetchError) as excinfo:
            fetch_url(
                "https://example.test/statistics.json",
                max_retries=1,
                backoff_seconds=0.0,
                client=client,
                sleep=lambda _: None,
            )

    assert len(requests) == 2
    assert "ConnectError" in str(excinfo.value)
    assert "after 2 attempt" in str(excinfo.value)


@pytest.mark.parametrize("body", [b"", b"   \n\t"])
def test_fetch_url_rejects_empty_response(body: bytes) -> None:
    with _client(lambda request: httpx.Response(200, content=body)) as client:
        with pytest.raises(FetchError, match="empty response"):
            fetch_url("https://example.test/statistics.json", client=client)


def test_fetch_url_with_zero_retries_makes_single_attempt() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, content=b"error")

    with _client(handler) as client:
        with pytest.raises(FetchError, match="after 1 attempt"):
            fetch_url(
                "https://example.test/statistics.json",
                max_retries=0,
                client=client,
                sleep=lambda _: None,
            )
    assert len(requests) == 1


def test_fetch_url_redacts_credentials_and_query_in_errors_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = "http://user:supersecret@example.test/export/statistics.json?token=querysecret"

    with caplog.at_level(logging.DEBUG, logger="portal_pipeline.fetch"):
        with _client(lambda request: httpx.Response(503, content=b"no")) as client:
            with pytest.raises(FetchError) as excinfo:
                fetch_url(
                    url,
                    max_retries=1,
                    backoff_seconds=0.0,
                    client=client,
                    sleep=lambda _: None,
                )

    message = str(excinfo.value)
    log_text = "\n".join(record.getMessage() + str(record.__dict__) for record in caplog.records)
    for text in (message, log_text):
        assert "supersecret" not in text
        assert "querysecret" not in text
        assert "REDACTED" in text


def test_redact_url() -> None:
    assert (
        redact_url("https://user:pw@example.test:8443/path?secret=1#frag")
        == "https://example.test:8443/path?REDACTED"
    )
    assert redact_url("https://example.test/path") == "https://example.test/path"


def test_fetch_file_success_and_source_url(tmp_path: Path) -> None:
    path = tmp_path / "statistics.json"
    path.write_bytes(BODY)
    assert fetch_file(path) == BODY


def test_fetch_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="not found"):
        fetch_file(tmp_path / "missing.json")


def test_fetch_file_directory(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="not a regular file"):
        fetch_file(tmp_path)


@pytest.mark.parametrize("content", [b"", b"  \n"])
def test_fetch_file_empty(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "empty.json"
    path.write_bytes(content)
    with pytest.raises(FetchError, match="empty"):
        fetch_file(path)


def test_fetch_source_file_returns_file_uri(tmp_path: Path) -> None:
    path = tmp_path / "statistics.json"
    path.write_bytes(BODY)
    source = SourceConfig(url=None, file=path)
    result = fetch_source(source)
    assert result.data == BODY
    assert result.source_url == path.resolve().as_uri()


def test_fetch_source_url_reads_token_from_environment() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=BODY)

    source = SourceConfig(
        url="https://example.test/statistics.json",
        file=None,
        token_env="MY_EXPORT_TOKEN",
    )
    with _client(handler) as client:
        result = fetch_source(source, client=client, environ={"MY_EXPORT_TOKEN": "env-token"})

    assert result.data == BODY
    assert result.source_url == "https://example.test/statistics.json"
    assert requests[0].headers["Authorization"] == "Bearer env-token"


def test_fetch_source_url_missing_token_env_raises_config_error() -> None:
    source = SourceConfig(
        url="https://example.test/statistics.json",
        file=None,
        token_env="MISSING_TOKEN",
    )
    with _client(lambda request: httpx.Response(200, content=BODY)) as client:
        with pytest.raises(ConfigError, match="MISSING_TOKEN"):
            fetch_source(source, client=client, environ={})


def test_fetch_source_without_url_or_file_raises_config_error() -> None:
    with pytest.raises(ConfigError):
        fetch_source(SourceConfig(url=None, file=None))
