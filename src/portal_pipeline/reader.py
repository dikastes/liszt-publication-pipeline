"""Read-only consumer for the active snapshot (TYPO3-like resolution)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .activation import ActiveStateError, read_active_pointer
from .models import ActivePointer, SnapshotManifest, StatisticsDocument
from .paths import StorageLayout
from .snapshot import (
    SnapshotError,
    VerifiedSnapshot,
    verify_snapshot,
)


class ActiveSnapshotError(RuntimeError):
    """Raised when no valid active snapshot can be resolved."""


@dataclass(frozen=True)
class ActiveSnapshot:
    pointer: ActivePointer
    snapshot_id: str
    snapshot_dir: Path
    manifest: SnapshotManifest
    statistics: StatisticsDocument


def resolve_active_snapshot(storage_dir: Path | str) -> ActiveSnapshot:
    """Resolve, verify and read the snapshot referenced by active.json.

    This mirrors what a read-only consumer such as TYPO3 should do: read
    active.json, reject unsafe snapshot IDs, check manifest/checksums and
    parse statistics.json. Raises ActiveSnapshotError with a readable
    reason for fallback/error handling.
    """
    layout = StorageLayout(storage_dir)
    try:
        pointer = read_active_pointer(layout)
    except ActiveStateError as exc:
        raise ActiveSnapshotError(str(exc)) from exc
    if pointer is None:
        raise ActiveSnapshotError(
            f"no active snapshot: {layout.active_file} does not exist"
        )
    try:
        verified: VerifiedSnapshot = verify_snapshot(layout, pointer.snapshot_id)
    except SnapshotError as exc:
        raise ActiveSnapshotError(str(exc)) from exc
    return ActiveSnapshot(
        pointer=pointer,
        snapshot_id=verified.snapshot_id,
        snapshot_dir=verified.snapshot_dir,
        manifest=verified.manifest,
        statistics=verified.statistics,
    )
