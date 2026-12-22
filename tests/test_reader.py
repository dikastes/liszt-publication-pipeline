from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import FIXED_NOW, FIXTURES_DIR, write_config
from portal_pipeline.activation import StorageLock
from portal_pipeline.config import PipelineConfig, load_config
from portal_pipeline.paths import StorageLayout
from portal_pipeline.pipeline import run_pipeline
from portal_pipeline.reader import ActiveSnapshotError, resolve_active_snapshot


def _config(tmp_path: Path, source_path: Path) -> PipelineConfig:
    storage = f'snapshot_dir = "{(tmp_path / "store").as_posix()}"\nkeep_last = 10\n'
    config_path = write_config(
        tmp_path,
        source=f'file = "{source_path.as_posix()}"',
        storage=storage,
    )
    return load_config(config_path, environ={})


@pytest.fixture
def activated(tmp_path: Path, valid_payload: dict[str, Any]):
    source = tmp_path / "source.json"
    source.write_text(json.dumps(valid_payload), encoding="utf-8")
    config = _config(tmp_path, source)
    outcome = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    assert outcome.exit_code == 0
    return config, source, StorageLayout(config.storage.snapshot_dir), outcome


def test_reader_resolves_active_snapshot_read_only(activated) -> None:
    config, source, layout, outcome = activated
    stats_before = layout.statistics_path(outcome.snapshot_id).read_bytes()
    manifest_before = layout.manifest_path(outcome.snapshot_id).read_bytes()
    active_before = layout.active_file.read_bytes()

    resolved = resolve_active_snapshot(layout.root)

    assert resolved.snapshot_id == outcome.snapshot_id
    assert resolved.pointer.snapshot_id == outcome.snapshot_id
    assert resolved.pointer.manifest == f"snapshots/{outcome.snapshot_id}/manifest.json"
    assert resolved.manifest.snapshot_id == outcome.snapshot_id
    assert resolved.statistics.schema_version == 2
    assert resolved.statistics.columns[0].total == 42
    assert resolved.statistics.columns[1].total == 57
    assert layout.statistics_path(outcome.snapshot_id).read_bytes() == stats_before
    assert layout.manifest_path(outcome.snapshot_id).read_bytes() == manifest_before
    assert layout.active_file.read_bytes() == active_before


def test_reader_works_while_pipeline_lock_is_held(activated) -> None:
    config, source, layout, outcome = activated
    with StorageLock(layout):
        resolved = resolve_active_snapshot(layout.root)
        assert resolved.snapshot_id == outcome.snapshot_id


def test_reader_missing_active_json_raises(tmp_path: Path) -> None:
    with pytest.raises(ActiveSnapshotError, match="does not exist"):
        resolve_active_snapshot(tmp_path / "store")
    (tmp_path / "store").mkdir()
    with pytest.raises(ActiveSnapshotError, match="no active snapshot"):
        resolve_active_snapshot(tmp_path / "store")


def test_reader_corrupt_active_json_raises(activated) -> None:
    config, source, layout, outcome = activated
    layout.active_file.write_text("{ broken", encoding="utf-8")
    with pytest.raises(ActiveSnapshotError, match="invalid JSON"):
        resolve_active_snapshot(layout.root)


def test_reader_rejects_path_traversal_in_active_json(activated) -> None:
    config, source, layout, outcome = activated
    layout.active_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "snapshot_id": "../outside",
                "manifest": "snapshots/../outside/manifest.json",
                "activated_at": "2026-12-22T10:15:01+00:00",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ActiveSnapshotError, match="invalid snapshot id"):
        resolve_active_snapshot(layout.root)


def test_reader_missing_snapshot_directory_raises(activated) -> None:
    config, source, layout, outcome = activated
    layout.active_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "snapshot_id": "20261222T101501Z-deadbeef",
                "manifest": "snapshots/20261222T101501Z-deadbeef/manifest.json",
                "activated_at": "2026-12-22T10:15:01+00:00",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ActiveSnapshotError, match="does not exist"):
        resolve_active_snapshot(layout.root)


def test_reader_detects_tampered_statistics(activated) -> None:
    config, source, layout, outcome = activated
    stats_path = layout.statistics_path(outcome.snapshot_id)
    stats_path.write_bytes(stats_path.read_bytes() + b" ")
    with pytest.raises(ActiveSnapshotError, match="mismatch"):
        resolve_active_snapshot(layout.root)


def test_reader_detects_tampered_manifest(activated) -> None:
    config, source, layout, outcome = activated
    manifest_path = layout.manifest_path(outcome.snapshot_id)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ActiveSnapshotError, match="does not match"):
        resolve_active_snapshot(layout.root)


def test_reader_gets_previous_active_after_failed_run(activated) -> None:
    config, source, layout, outcome = activated
    source.write_text("{ broken", encoding="utf-8")
    failed = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    assert failed.exit_code == 1
    resolved = resolve_active_snapshot(layout.root)
    assert resolved.snapshot_id == outcome.snapshot_id
    assert resolved.statistics.columns[0].total == 42
