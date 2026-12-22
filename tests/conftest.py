from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 12, 22, 10, 15, 1, tzinfo=timezone.utc)


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def valid_payload() -> dict[str, Any]:
    return copy.deepcopy(load_fixture("statistics_valid.json"))


@pytest.fixture
def empty_source_types_payload() -> dict[str, Any]:
    return copy.deepcopy(load_fixture("statistics_empty_source_types.json"))


@pytest.fixture
def multiple_source_types_payload() -> dict[str, Any]:
    return copy.deepcopy(load_fixture("statistics_multiple_source_types.json"))


@pytest.fixture
def fixed_now() -> datetime:
    return FIXED_NOW


def write_config(
    directory: Path,
    *,
    source: str,
    storage: str | None = None,
    filename: str = "pipeline.toml",
) -> Path:
    snapshot_dir = (directory / "store").as_posix()
    if storage is None:
        storage = f'snapshot_dir = "{snapshot_dir}"\nkeep_last = 10\n'
    config_path = directory / filename
    config_path.write_text(
        f"[source]\n{source}\n\n[storage]\n{storage}\n",
        encoding="utf-8",
    )
    return config_path


@pytest.fixture
def config_factory(tmp_path: Path):
    def _make(source: str, storage: str | None = None) -> Path:
        return write_config(tmp_path, source=source, storage=storage)

    return _make
