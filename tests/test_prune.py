from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

from portal_pipeline.paths import InvalidSnapshotIdError, StorageLayout
from portal_pipeline.prune import (
    PruneError,
    list_snapshot_ids,
    prune_snapshots,
)

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def layout(tmp_path: Path) -> StorageLayout:
    return StorageLayout(tmp_path / "store")


def _make_snapshot(layout: StorageLayout, snapshot_id: str) -> Path:
    path = layout.snapshots_dir / snapshot_id
    path.mkdir(parents=True, exist_ok=True)
    (path / "marker.txt").write_text(snapshot_id, encoding="utf-8")
    return path


def _ids() -> list[str]:
    return [
        "20261222T100000Z-aaaaaaaa",
        "20261222T100001Z-bbbbbbbb",
        "20261222T100002Z-cccccccc",
        "20261222T100003Z-dddddddd",
        "20261222T100004Z-eeeeeeee",
    ]


def test_list_snapshot_ids_sorted_newest_first(layout: StorageLayout) -> None:
    for snapshot_id in reversed(_ids()):
        _make_snapshot(layout, snapshot_id)
    assert list_snapshot_ids(layout) == list(reversed(_ids()))


def test_list_snapshot_ids_without_snapshots_dir(layout: StorageLayout) -> None:
    assert list_snapshot_ids(layout) == []


def test_prune_keeps_last_n_snapshots(layout: StorageLayout) -> None:
    ids = _ids()
    for snapshot_id in ids:
        _make_snapshot(layout, snapshot_id)

    result = prune_snapshots(
        layout,
        keep_last=2,
        active_snapshot_id=ids[-1],
        current_snapshot_id=ids[-1],
        now=NOW,
    )

    assert set(result.deleted) == set(ids[:3])
    assert result.kept == [ids[-1], ids[-2]]
    assert sorted(p.name for p in layout.snapshots_dir.iterdir()) == sorted(ids[-2:])
    assert result.failed == {}


def test_prune_never_deletes_active_or_current_snapshot(layout: StorageLayout) -> None:
    ids = _ids()
    for snapshot_id in ids:
        _make_snapshot(layout, snapshot_id)

    result = prune_snapshots(
        layout,
        keep_last=1,
        active_snapshot_id=ids[0],
        current_snapshot_id=ids[1],
        now=NOW,
    )

    assert ids[0] in result.kept
    assert ids[1] in result.kept
    assert ids[-1] in result.kept
    assert set(result.deleted) == {ids[2], ids[3]}
    for snapshot_id in (ids[0], ids[1], ids[-1]):
        assert layout.snapshot_dir(snapshot_id).is_dir()


def test_prune_with_max_age_days(layout: StorageLayout) -> None:
    young = "20261220T120000Z-aaaaaaaa"  # 2 days old
    edge = "20261215T120000Z-bbbbbbbb"  # 7 days old (kept at cutoff)
    old = "20261210T120000Z-cccccccc"  # 12 days old
    for snapshot_id in (young, edge, old):
        _make_snapshot(layout, snapshot_id)

    result = prune_snapshots(
        layout,
        keep_last=10,
        active_snapshot_id=young,
        current_snapshot_id=young,
        max_age_days=7,
        now=NOW,
    )

    assert result.deleted == [old]
    assert young in result.kept and edge in result.kept


def test_prune_protects_active_snapshot_from_age_pruning(layout: StorageLayout) -> None:
    old_active = "20261201T120000Z-aaaaaaaa"
    old_inactive = "20261201T110000Z-bbbbbbbb"
    for snapshot_id in (old_active, old_inactive):
        _make_snapshot(layout, snapshot_id)

    result = prune_snapshots(
        layout,
        keep_last=10,
        active_snapshot_id=old_active,
        current_snapshot_id=old_active,
        max_age_days=3,
        now=NOW,
    )

    assert result.deleted == [old_inactive]
    assert layout.snapshot_dir(old_active).is_dir()


def test_prune_ignores_files_and_invalid_directory_names(
    layout: StorageLayout, caplog: pytest.LogCaptureFixture
) -> None:
    valid = "20261222T100000Z-aaaaaaaa"
    _make_snapshot(layout, valid)
    (layout.snapshots_dir / "notes.txt").write_text("x", encoding="utf-8")
    invalid_dir = layout.snapshots_dir / "not a snapshot"
    invalid_dir.mkdir()

    with caplog.at_level(logging.WARNING, logger="portal_pipeline.prune"):
        result = prune_snapshots(layout, keep_last=1, active_snapshot_id=valid, now=NOW)

    assert result.deleted == []
    assert invalid_dir.is_dir()
    assert (layout.snapshots_dir / "notes.txt").is_file()
    assert any("Ignoring unexpected directory" in record.getMessage() for record in caplog.records)


def test_prune_does_not_touch_incoming(layout: StorageLayout) -> None:
    layout.incoming_dir.mkdir(parents=True)
    leftover = layout.incoming_dir / "old.tmp"
    leftover.mkdir()
    result = prune_snapshots(layout, keep_last=1, now=NOW)
    assert result.deleted == []
    assert leftover.is_dir()


def test_prune_rejects_invalid_parameters(layout: StorageLayout) -> None:
    with pytest.raises(PruneError):
        prune_snapshots(layout, keep_last=0)
    with pytest.raises(PruneError):
        prune_snapshots(layout, keep_last=1, max_age_days=0)
    with pytest.raises(InvalidSnapshotIdError):
        prune_snapshots(layout, keep_last=1, active_snapshot_id="../evil")


def test_prune_reports_deletion_failures_and_continues(
    layout: StorageLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = _ids()
    for snapshot_id in ids:
        _make_snapshot(layout, snapshot_id)

    from portal_pipeline import prune as prune_module

    real_rmtree = prune_module.shutil.rmtree
    failing_name = ids[0]

    def flaky_rmtree(path, *args, **kwargs):
        if Path(path).name == failing_name:
            raise OSError("permission denied")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(prune_module.shutil, "rmtree", flaky_rmtree)
    result = prune_snapshots(
        layout,
        keep_last=2,
        active_snapshot_id=ids[-1],
        current_snapshot_id=ids[-1],
        now=NOW,
    )

    assert failing_name in result.failed
    assert failing_name not in result.deleted
    assert set(result.deleted) == set(ids[1:3])
    assert layout.snapshot_dir(failing_name).is_dir()


def test_prune_uses_mtime_for_ids_without_timestamp_prefix(layout: StorageLayout) -> None:
    import os

    old = "manual-snapshot"
    new = "20261222T110000Z-aaaaaaaa"
    old_path = _make_snapshot(layout, old)
    _make_snapshot(layout, new)
    old_timestamp = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()
    os.utime(old_path, (old_timestamp, old_timestamp))

    result = prune_snapshots(
        layout,
        keep_last=10,
        active_snapshot_id=new,
        current_snapshot_id=new,
        max_age_days=7,
        now=NOW,
    )
    assert result.deleted == [old]
