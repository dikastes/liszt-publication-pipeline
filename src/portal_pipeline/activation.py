"""Exclusive locking, atomic active.json management and snapshot activation."""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
from datetime import datetime

from pydantic import ValidationError

from .atomic import atomic_write_bytes
from .models import ACTIVE_SCHEMA_VERSION, ActivePointer
from .paths import InvalidSnapshotIdError, StorageLayout, validate_snapshot_id
from .snapshot import (
    VerifiedSnapshot,
    canonical_json_bytes,
    utc_iso,
    utc_now,
    verify_snapshot,
)

logger = logging.getLogger(__name__)


class LockError(RuntimeError):
    """Raised when another pipeline run holds the storage lock."""


class ActiveStateError(RuntimeError):
    """Raised when active.json is unreadable or structurally invalid."""


class ActivationError(RuntimeError):
    """Raised when active.json cannot be updated."""


class StorageLock:
    """Non-blocking exclusive ``fcntl.flock`` on ``<storage>/.lock``."""

    def __init__(self, layout: StorageLayout) -> None:
        self.layout = layout
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        self.layout.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.layout.lock_file, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise LockError(
                    f"lock is held by another pipeline run: {self.layout.lock_file}"
                ) from exc
            raise
        self._fd = fd
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            os.fsync(fd)
        except OSError:  # pragma: no cover - best effort diagnostics only
            pass

    def release(self) -> None:
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> StorageLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()


def read_active_pointer(layout: StorageLayout) -> ActivePointer | None:
    """Read and validate active.json, or return None if it does not exist."""
    active_path = layout.active_file
    if not active_path.exists():
        return None
    if not active_path.is_file():
        raise ActiveStateError(f"active.json is not a regular file: {active_path}")
    try:
        raw = active_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ActiveStateError(f"cannot read active.json: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ActiveStateError(f"active.json contains invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ActiveStateError("active.json top-level value must be an object")
    try:
        return ActivePointer.model_validate(data)
    except ValidationError as exc:
        raise ActiveStateError(f"active.json is invalid: {exc}") from exc


def build_active_payload(snapshot_id: str, activated_at: datetime) -> dict[str, object]:
    sid = validate_snapshot_id(snapshot_id)
    return {
        "schema_version": ACTIVE_SCHEMA_VERSION,
        "snapshot_id": sid,
        "manifest": f"snapshots/{sid}/manifest.json",
        "activated_at": utc_iso(activated_at),
    }


def write_active_pointer(
    layout: StorageLayout,
    snapshot_id: str,
    activated_at: datetime | None = None,
) -> ActivePointer:
    """Atomically replace active.json (temp file + os.replace)."""
    try:
        payload = build_active_payload(snapshot_id, activated_at or utc_now())
    except InvalidSnapshotIdError as exc:
        raise ActivationError(str(exc)) from exc
    try:
        pointer = ActivePointer.model_validate(payload)
    except ValidationError as exc:  # pragma: no cover - defensive
        raise ActivationError(f"generated active.json is invalid: {exc}") from exc
    data = canonical_json_bytes(payload)
    try:
        atomic_write_bytes(layout.active_file, data)
    except OSError as exc:
        raise ActivationError(f"cannot update active.json: {exc}") from exc
    logger.info(
        "active.json updated",
        extra={"snapshot_id": pointer.snapshot_id},
    )
    return pointer


def activate_snapshot(
    layout: StorageLayout,
    snapshot_id: str,
    *,
    now: datetime | None = None,
) -> VerifiedSnapshot:
    """Verify a snapshot thoroughly, then atomically point active.json at it.

    If verification fails, active.json is not touched.
    """
    verified = verify_snapshot(layout, snapshot_id)
    write_active_pointer(layout, snapshot_id, now or utc_now())
    return verified
