"""Path layout, snapshot ID validation and traversal protection."""

from __future__ import annotations

import re
from pathlib import Path

_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_SNAPSHOT_ID_LENGTH = 128


class InvalidSnapshotIdError(ValueError):
    """Raised when a snapshot ID contains unsafe characters or traverses paths."""


def is_valid_snapshot_id(snapshot_id: object) -> bool:
    """Return True if *snapshot_id* is safe to use as a single path component."""
    if not isinstance(snapshot_id, str):
        return False
    if not snapshot_id or len(snapshot_id) > _MAX_SNAPSHOT_ID_LENGTH:
        return False
    if snapshot_id in {".", ".."}:
        return False
    return _SNAPSHOT_ID_RE.fullmatch(snapshot_id) is not None


def validate_snapshot_id(snapshot_id: object) -> str:
    """Validate *snapshot_id* and return it, or raise InvalidSnapshotIdError."""
    if not is_valid_snapshot_id(snapshot_id):
        raise InvalidSnapshotIdError(
            f"invalid snapshot id {snapshot_id!r}: only [A-Za-z0-9._-] is allowed "
            "and '.'/'..' are forbidden"
        )
    assert isinstance(snapshot_id, str)
    return snapshot_id


def ensure_within(base: Path, candidate: Path) -> Path:
    """Resolve *candidate* and ensure it is a strict child of *base*.

    Both paths are resolved first, so symlinks cannot escape the storage root.
    """
    base_resolved = base.resolve()
    candidate_resolved = candidate.resolve()
    if candidate_resolved == base_resolved or base_resolved not in candidate_resolved.parents:
        raise InvalidSnapshotIdError(
            f"path {candidate!s} escapes storage directory {base!s}"
        )
    return candidate_resolved


class StorageLayout:
    """Directory layout below the configured snapshot storage directory.

    <root>/
      incoming/
      snapshots/
        <snapshot-id>/
          manifest.json
          statistics.json
      active.json
      status.json
      .lock
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    @property
    def incoming_dir(self) -> Path:
        return self.root / "incoming"

    @property
    def snapshots_dir(self) -> Path:
        return self.root / "snapshots"

    @property
    def active_file(self) -> Path:
        return self.root / "active.json"

    @property
    def status_file(self) -> Path:
        return self.root / "status.json"

    @property
    def lock_file(self) -> Path:
        return self.root / ".lock"

    def snapshot_dir(self, snapshot_id: str) -> Path:
        sid = validate_snapshot_id(snapshot_id)
        return ensure_within(self.snapshots_dir, self.snapshots_dir / sid)

    def incoming_tmp_dir(self, snapshot_id: str) -> Path:
        sid = validate_snapshot_id(snapshot_id)
        return ensure_within(self.incoming_dir, self.incoming_dir / f"{sid}.tmp")

    def manifest_path(self, snapshot_id: str) -> Path:
        return self.snapshot_dir(snapshot_id) / "manifest.json"

    def statistics_path(self, snapshot_id: str) -> Path:
        return self.snapshot_dir(snapshot_id) / "statistics.json"
