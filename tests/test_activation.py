from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import FIXED_NOW, FIXTURES_DIR
from portal_pipeline import atomic as atomic_module
from portal_pipeline.activation import (
    ActiveStateError,
    ActivationError,
    LockError,
    StorageLock,
    activate_snapshot,
    build_active_payload,
    read_active_pointer,
    write_active_pointer,
)
from portal_pipeline.atomic import atomic_write_bytes
from portal_pipeline.paths import StorageLayout
from portal_pipeline.snapshot import SnapshotError, SnapshotVerificationError, write_snapshot
from portal_pipeline.validate import parse_statistics

SOURCE_URL = "http://localhost:8000/edwoca/export/statistics.json"


@pytest.fixture
def document():
    return parse_statistics((FIXTURES_DIR / "statistics_valid.json").read_bytes())


@pytest.fixture
def layout(tmp_path: Path) -> StorageLayout:
    return StorageLayout(tmp_path / "store")


def _snapshot(layout: StorageLayout, document, when: datetime = FIXED_NOW):
    return write_snapshot(layout, document, source_url=SOURCE_URL, now=when)


def test_lock_blocks_parallel_run_until_released(layout: StorageLayout) -> None:
    first = StorageLock(layout)
    first.acquire()
    try:
        assert layout.lock_file.is_file()
        assert layout.lock_file.read_text(encoding="ascii").strip().isdigit()
        second = StorageLock(layout)
        with pytest.raises(LockError):
            second.acquire()
    finally:
        first.release()

    third = StorageLock(layout)
    with third:
        pass
    with StorageLock(layout):
        pass


def test_write_active_pointer_content(layout: StorageLayout, document) -> None:
    info = _snapshot(layout, document)
    pointer = write_active_pointer(layout, info.snapshot_id, FIXED_NOW)

    assert pointer.snapshot_id == info.snapshot_id
    assert pointer.manifest == f"snapshots/{info.snapshot_id}/manifest.json"
    assert pointer.activated_at == FIXED_NOW

    raw = json.loads(layout.active_file.read_text(encoding="utf-8"))
    assert raw == {
        "schema_version": 1,
        "snapshot_id": info.snapshot_id,
        "manifest": f"snapshots/{info.snapshot_id}/manifest.json",
        "activated_at": "2026-12-22T10:15:01+00:00",
    }
    assert [p.name for p in layout.root.iterdir() if p.name.startswith(".active")] == []


def test_build_active_payload_rejects_traversal() -> None:
    with pytest.raises(Exception):
        build_active_payload("../evil", FIXED_NOW)
    with pytest.raises(ActivationError):
        # write_active_pointer wraps the validation error
        layout = StorageLayout("/tmp/unused")
        write_active_pointer(layout, "../evil", FIXED_NOW)


def test_activate_snapshot_verifies_before_writing_active_json(
    layout: StorageLayout, document
) -> None:
    info = _snapshot(layout, document)
    stats_path = info.path / "statistics.json"
    stats_path.write_bytes(stats_path.read_bytes() + b" ")

    with pytest.raises(SnapshotVerificationError):
        activate_snapshot(layout, info.snapshot_id, now=FIXED_NOW)
    assert not layout.active_file.exists()


def test_activation_failure_keeps_previous_active_pointer(
    layout: StorageLayout, document, valid_payload, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _snapshot(layout, document)
    activate_snapshot(layout, first.snapshot_id, now=FIXED_NOW)
    active_before = layout.active_file.read_bytes()

    valid_payload["columns"][0]["total"] = 43
    valid_payload["columns"][0]["unlinked"] = 12
    other_document = parse_statistics(json.dumps(valid_payload))
    second = _snapshot(layout, other_document, when=FIXED_NOW)
    (second.path / "statistics.json").write_bytes(b"corrupted")

    with pytest.raises(SnapshotVerificationError):
        activate_snapshot(layout, second.snapshot_id, now=FIXED_NOW)
    assert layout.active_file.read_bytes() == active_before
    assert read_active_pointer(layout).snapshot_id == first.snapshot_id


def test_write_failure_during_activation_keeps_old_active_json(
    layout: StorageLayout, document, valid_payload, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _snapshot(layout, document)
    activate_snapshot(layout, first.snapshot_id, now=FIXED_NOW)
    active_before = layout.active_file.read_bytes()

    valid_payload["columns"][0]["total"] = 43
    valid_payload["columns"][0]["unlinked"] = 12
    second_doc = parse_statistics(json.dumps(valid_payload))
    second = _snapshot(layout, second_doc, when=FIXED_NOW)

    def failing_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(atomic_module.os, "replace", failing_replace)
    with pytest.raises(ActivationError, match="cannot update active.json"):
        activate_snapshot(layout, second.snapshot_id, now=FIXED_NOW)

    assert layout.active_file.read_bytes() == active_before
    assert [p.name for p in layout.root.iterdir() if p.name.startswith(".active")] == []


def test_activate_missing_snapshot_does_not_touch_active_json(
    layout: StorageLayout, document
) -> None:
    first = _snapshot(layout, document)
    activate_snapshot(layout, first.snapshot_id, now=FIXED_NOW)
    active_before = layout.active_file.read_bytes()

    with pytest.raises(SnapshotError):
        activate_snapshot(layout, "20261222T101501Z-deadbeef", now=FIXED_NOW)
    assert layout.active_file.read_bytes() == active_before


def test_read_active_pointer_returns_none_when_missing(layout: StorageLayout) -> None:
    assert read_active_pointer(layout) is None


def test_read_active_pointer_valid(layout: StorageLayout, document) -> None:
    info = _snapshot(layout, document)
    write_active_pointer(layout, info.snapshot_id, FIXED_NOW)
    pointer = read_active_pointer(layout)
    assert pointer is not None
    assert pointer.snapshot_id == info.snapshot_id


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        ("{", "invalid JSON"),
        ("[]", "object"),
        ("", "invalid JSON"),
        ('{"schema_version": 1}', "invalid"),
        (
            json.dumps(
                {
                    "schema_version": 2,
                    "snapshot_id": "abc",
                    "manifest": "snapshots/abc/manifest.json",
                    "activated_at": "2026-12-22T10:15:01+00:00",
                }
            ),
            "schema_version",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "snapshot_id": "abc",
                    "manifest": "snapshots/other/manifest.json",
                    "activated_at": "2026-12-22T10:15:01+00:00",
                }
            ),
            "does not reference",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "snapshot_id": "../evil",
                    "manifest": "snapshots/../evil/manifest.json",
                    "activated_at": "2026-12-22T10:15:01+00:00",
                }
            ),
            "invalid snapshot id",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "snapshot_id": "abc",
                    "manifest": "snapshots/abc/manifest.json",
                    "activated_at": "2026-12-22T10:15:01",
                }
            ),
            "timezone",
        ),
    ],
)
def test_read_active_pointer_rejects_invalid_content(
    layout: StorageLayout, content: str, fragment: str
) -> None:
    layout.root.mkdir(parents=True, exist_ok=True)
    layout.active_file.write_text(content, encoding="utf-8")
    with pytest.raises(ActiveStateError) as excinfo:
        read_active_pointer(layout)
    assert fragment.lower() in str(excinfo.value).lower()


def test_atomic_write_bytes_failure_preserves_target_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "data.json"
    target.write_bytes(b"old")
    monkeypatch.setattr(
        atomic_module.os,
        "replace",
        lambda src, dst: (_ for _ in ()).throw(OSError("boom")),
    )
    with pytest.raises(OSError, match="boom"):
        atomic_write_bytes(target, b"new")

    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["data.json"]


def test_atomic_write_bytes_replaces_content(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "data.json"
    target.parent.mkdir()
    target.write_bytes(b"old")
    atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"new"
    assert [p.name for p in target.parent.iterdir()] == ["data.json"]


def test_activate_snapshot_returns_verified_snapshot(layout: StorageLayout, document) -> None:
    info = _snapshot(layout, document)
    verified = activate_snapshot(layout, info.snapshot_id, now=FIXED_NOW)
    assert verified.snapshot_id == info.snapshot_id
    assert read_active_pointer(layout).snapshot_id == info.snapshot_id
