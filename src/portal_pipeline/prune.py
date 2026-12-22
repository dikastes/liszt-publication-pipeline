"""Retention/pruning of old snapshots (never active or freshly written ones)."""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .paths import StorageLayout, is_valid_snapshot_id, validate_snapshot_id
from .snapshot import utc_now

logger = logging.getLogger(__name__)

_SNAPSHOT_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%SZ"
_SNAPSHOT_TIMESTAMP_LENGTH = 16  # len("20261222T101500Z")


class PruneError(ValueError):
    """Raised for invalid prune parameters."""


@dataclass(frozen=True)
class PruneResult:
    kept: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def list_snapshot_ids(layout: StorageLayout) -> list[str]:
    """Return valid snapshot directory names sorted newest-first."""
    snapshots_dir = layout.snapshots_dir
    if not snapshots_dir.is_dir():
        return []
    ids: list[str] = []
    for child in snapshots_dir.iterdir():
        if not child.is_dir():
            continue
        if is_valid_snapshot_id(child.name):
            ids.append(child.name)
        else:
            logger.warning(
                "Ignoring unexpected directory in snapshots directory",
                extra={"path": str(child)},
            )
    return sorted(ids, reverse=True)


def _snapshot_created_at(layout: StorageLayout, snapshot_id: str) -> datetime:
    prefix = snapshot_id[:_SNAPSHOT_TIMESTAMP_LENGTH]
    try:
        return datetime.strptime(prefix, _SNAPSHOT_TIMESTAMP_FORMAT).replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        try:
            mtime = layout.snapshot_dir(snapshot_id).stat().st_mtime
        except OSError:  # pragma: no cover - directory vanished
            return datetime.min.replace(tzinfo=timezone.utc)
        return datetime.fromtimestamp(mtime, tz=timezone.utc)


def prune_snapshots(
    layout: StorageLayout,
    *,
    keep_last: int,
    active_snapshot_id: str | None = None,
    current_snapshot_id: str | None = None,
    max_age_days: int | None = None,
    now: datetime | None = None,
) -> PruneResult:
    """Delete old snapshots according to ``keep_last`` and optional max age.

    A snapshot is kept if it is protected (active or freshly written) or if
    it is among the newest ``keep_last`` snapshots and (when configured) not
    older than ``max_age_days``. Pruning must only be called after a
    successful activation.
    """
    if keep_last < 1:
        raise PruneError("keep_last must be >= 1")
    if max_age_days is not None and max_age_days < 1:
        raise PruneError("max_age_days must be >= 1 or None")
    if active_snapshot_id is not None:
        validate_snapshot_id(active_snapshot_id)
    if current_snapshot_id is not None:
        validate_snapshot_id(current_snapshot_id)

    reference_now = now or utc_now()
    if reference_now.tzinfo is None or reference_now.tzinfo.utcoffset(reference_now) is None:
        reference_now = reference_now.replace(tzinfo=timezone.utc)
    else:
        reference_now = reference_now.astimezone(timezone.utc)

    cutoff = (
        reference_now - timedelta(days=max_age_days)
        if max_age_days is not None
        else None
    )
    protected = {
        sid for sid in (active_snapshot_id, current_snapshot_id) if sid is not None
    }

    snapshot_ids = list_snapshot_ids(layout)
    kept: list[str] = []
    deleted: list[str] = []
    failed: dict[str, str] = {}

    for index, snapshot_id in enumerate(snapshot_ids):
        within_count = index < keep_last
        within_age = cutoff is None or _snapshot_created_at(layout, snapshot_id) >= cutoff
        if snapshot_id in protected or (within_count and within_age):
            kept.append(snapshot_id)
            continue
        try:
            path = layout.snapshot_dir(snapshot_id)
            shutil.rmtree(path)
        except Exception as exc:  # noqa: BLE001 - report and continue pruning
            failed[snapshot_id] = str(exc)
            logger.error(
                "Failed to prune snapshot",
                extra={"snapshot_id": snapshot_id, "error": str(exc)},
            )
            continue
        deleted.append(snapshot_id)
        logger.info("Pruned old snapshot", extra={"snapshot_id": snapshot_id})

    return PruneResult(kept=kept, deleted=deleted, failed=failed)
