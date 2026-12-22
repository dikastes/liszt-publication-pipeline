"""Configuration loading from TOML and environment variables."""

from __future__ import annotations

import math
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ENV_SOURCE_URL = "PORTAL_PIPELINE_SOURCE_URL"
ENV_SOURCE_FILE = "PORTAL_PIPELINE_SOURCE_FILE"
ENV_SNAPSHOT_DIR = "PORTAL_PIPELINE_SNAPSHOT_DIR"
ENV_KEEP_LAST = "PORTAL_PIPELINE_KEEP_LAST"

_TOP_LEVEL_KEYS = {"source", "storage"}
_SOURCE_KEYS = {"url", "file", "timeout_seconds", "max_retries", "backoff_seconds", "token_env"}
_STORAGE_KEYS = {"snapshot_dir", "keep_last", "max_age_days"}


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass(frozen=True)
class SourceConfig:
    url: str | None
    file: Path | None
    timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_seconds: float = 0.5
    token_env: str | None = None

    @property
    def description_url(self) -> str:
        """URL recorded in manifests (HTTP URL or file:// URI)."""
        if self.url is not None:
            return self.url
        assert self.file is not None
        return self.file.resolve().as_uri()


@dataclass(frozen=True)
class StorageConfig:
    snapshot_dir: Path
    keep_last: int = 10
    max_age_days: int | None = None


@dataclass(frozen=True)
class PipelineConfig:
    source: SourceConfig
    storage: StorageConfig
    config_path: Path | None = None


def _resolve_config_path(value: str, config_dir: Path, key: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = config_dir / path
    try:
        return path.resolve()
    except OSError as exc:  # pragma: no cover - defensive
        raise ConfigError(f"cannot resolve path for {key}: {exc}") from exc


def _resolve_cwd_path(value: str, key: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        return path.resolve()
    except OSError as exc:  # pragma: no cover - defensive
        raise ConfigError(f"cannot resolve path for {key}: {exc}") from exc


def _optional_str(table: dict[str, Any], key: str, section: str) -> str | None:
    if key not in table:
        return None
    value = table[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"[{section}].{key} must be a non-empty string")
    return value.strip()


def _validate_http_url(value: str, key: str) -> str:
    if any(char.isspace() for char in value):
        raise ConfigError(f"{key} must not contain whitespace")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{key} must be an http:// or https:// URL")
    return value


def _number(table: dict[str, Any], key: str, section: str, default: float, *, minimum: float = 0.0, exclusive_minimum: bool = False) -> float:
    if key not in table:
        return default
    value = table[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[{section}].{key} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ConfigError(f"[{section}].{key} must be a finite number")
    if number < minimum or (exclusive_minimum and number == minimum):
        comparator = ">" if exclusive_minimum else ">="
        raise ConfigError(f"[{section}].{key} must be {comparator} {minimum:g}")
    return number


def _integer(table: dict[str, Any], key: str, section: str, default: int | None, *, minimum: int) -> int | None:
    if key not in table:
        return default
    value = table[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"[{section}].{key} must be an integer")
    if value < minimum:
        raise ConfigError(f"[{section}].{key} must be >= {minimum}")
    return value


def _ensure_known_keys(table: dict[str, Any], allowed: set[str], section: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"unknown key(s) in [{section}]: {', '.join(unknown)}")


def load_config(
    path: Path | str,
    *,
    source_file_override: Path | str | None = None,
    source_url_override: str | None = None,
    snapshot_dir_override: Path | str | None = None,
    keep_last_override: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> PipelineConfig:
    """Load and validate a TOML configuration file.

    Precedence for overrides: CLI parameters > environment variables > TOML.
    Relative paths inside the TOML file are resolved against the directory
    containing the config file; relative CLI/env paths against the current
    working directory.
    """
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")
    config_path = config_path.resolve()

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc
    try:
        raw = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("configuration root must be a table")
    _ensure_known_keys(raw, _TOP_LEVEL_KEYS, "<root>")
    if "source" not in raw or not isinstance(raw["source"], dict):
        raise ConfigError("missing [source] section")
    if "storage" not in raw or not isinstance(raw["storage"], dict):
        raise ConfigError("missing [storage] section")

    source_table: dict[str, Any] = raw["source"]
    storage_table: dict[str, Any] = raw["storage"]
    _ensure_known_keys(source_table, _SOURCE_KEYS, "source")
    _ensure_known_keys(storage_table, _STORAGE_KEYS, "storage")
    config_dir = config_path.parent

    url = _optional_str(source_table, "url", "source")
    file_value = _optional_str(source_table, "file", "source")
    file_path = _resolve_config_path(file_value, config_dir, "source.file") if file_value else None
    if url is not None and file_path is not None:
        raise ConfigError("configure either [source].url or [source].file, not both")
    if url is None and file_path is None:
        raise ConfigError("missing source: configure [source].url or [source].file")
    if url is not None:
        url = _validate_http_url(url, "[source].url")

    timeout_seconds = _number(
        source_table, "timeout_seconds", "source", 30.0, minimum=0.0, exclusive_minimum=True
    )
    backoff_seconds = _number(source_table, "backoff_seconds", "source", 0.5, minimum=0.0)
    max_retries_value = _integer(source_table, "max_retries", "source", 3, minimum=0)
    assert max_retries_value is not None
    token_env = _optional_str(source_table, "token_env", "source")

    snapshot_dir_value = _optional_str(storage_table, "snapshot_dir", "storage")
    if snapshot_dir_value is None:
        raise ConfigError("missing [storage].snapshot_dir")
    snapshot_dir = _resolve_config_path(snapshot_dir_value, config_dir, "storage.snapshot_dir")
    keep_last_value = _integer(storage_table, "keep_last", "storage", 10, minimum=1)
    assert keep_last_value is not None
    max_age_days = _integer(storage_table, "max_age_days", "storage", None, minimum=1)

    env = os.environ if environ is None else environ
    env_url = env.get(ENV_SOURCE_URL)
    env_file = env.get(ENV_SOURCE_FILE)
    if env_url and env_file:
        raise ConfigError(f"set either {ENV_SOURCE_URL} or {ENV_SOURCE_FILE}, not both")
    if env_url:
        url = _validate_http_url(env_url, ENV_SOURCE_URL)
        file_path = None
    elif env_file:
        file_path = _resolve_cwd_path(env_file, ENV_SOURCE_FILE)
        url = None

    if env.get(ENV_SNAPSHOT_DIR):
        snapshot_dir = _resolve_cwd_path(env[ENV_SNAPSHOT_DIR], ENV_SNAPSHOT_DIR)
    if env.get(ENV_KEEP_LAST):
        try:
            keep_last_value = int(env[ENV_KEEP_LAST])
        except ValueError as exc:
            raise ConfigError(f"{ENV_KEEP_LAST} must be an integer") from exc
        if keep_last_value < 1:
            raise ConfigError(f"{ENV_KEEP_LAST} must be >= 1")

    if source_file_override is not None and source_url_override is not None:
        raise ConfigError("use either --source-file or --source-url, not both")
    if source_file_override is not None:
        file_path = _resolve_cwd_path(str(source_file_override), "--source-file")
        url = None
    elif source_url_override is not None:
        url = _validate_http_url(source_url_override, "--source-url")
        file_path = None
    if snapshot_dir_override is not None:
        snapshot_dir = _resolve_cwd_path(str(snapshot_dir_override), "--snapshot-dir")
    if keep_last_override is not None:
        if keep_last_override < 1:
            raise ConfigError("--keep-last must be >= 1")
        keep_last_value = keep_last_override

    if (url is None) == (file_path is None):
        raise ConfigError("configure exactly one source: [source].url or [source].file")

    return PipelineConfig(
        source=SourceConfig(
            url=url,
            file=file_path,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries_value,
            backoff_seconds=backoff_seconds,
            token_env=token_env,
        ),
        storage=StorageConfig(
            snapshot_dir=snapshot_dir,
            keep_last=keep_last_value,
            max_age_days=max_age_days,
        ),
        config_path=config_path,
    )


def resolve_token(token_env: str | None, environ: Mapping[str, str] | None = None) -> str | None:
    """Read the optional bearer token from the configured environment variable."""
    if token_env is None:
        return None
    env = os.environ if environ is None else environ
    value = env.get(token_env)
    if not value:
        raise ConfigError(
            f"environment variable {token_env} (source.token_env) is not set or empty"
        )
    return value
