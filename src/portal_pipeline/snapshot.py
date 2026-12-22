"""Immutable snapshot creation, canonical serialization and verification."""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .models import (
    MANIFEST_SCHEMA_VERSION,
    SnapshotManifest,
    StatisticsDocument,
)
from .paths import InvalidSnapshotIdError, StorageLayout, validate_snapshot_id
from .validate import StatisticsValidationError, parse_statistics

logger = logging.getLogger(__name__)


class SnapshotError(RuntimeError):
    """Raised when writing or verifying a snapshot fails."""


class SnapshotVerificationError(SnapshotError):
    """Raised when an existing snapshot is missing files or fails its checksum."""


@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_id: str
    path: Path
    sha256: str
    created_at: str
    created: bool
    manifest: SnapshotManifest


@dataclass(frozen=True)
class VerifiedSnapshot:
    snapshot_id: str
    snapshot_dir: Path
    manifest: SnapshotManifest
    statistics: StatisticsDocument
    statistics_bytes: bytes


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def utc_iso(value: datetime) -> str:
    """ISO-8601 UTC timestamp in seconds precision, e.g. 2026-12-22T10:15:01+00:00."""
    return _to_utc(value).replace(microsecond=0).isoformat()


def sha256_hex(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def canonical_json_bytes(data: Any) -> bytes:
    """Deterministic UTF-8 JSON: sorted keys, two-space indent, trailing newline."""
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return text.encode("utf-8")


def make_snapshot_id(now: datetime, content_sha256: str) -> str:
    timestamp = _to_utc(now).strftime("%Y%m%dT%H%M%SZ")
    snapshot_id = f"{timestamp}-{content_sha256[:8]}"
    return validate_snapshot_id(snapshot_id)


def canonical_statistics_bytes(document: StatisticsDocument) -> bytes:
    return canonical_json_bytes(document.to_canonical_dict())


def _write_bytes_fsync(path: Path, data: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # pragma: no cover - platform dependent
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover - platform dependent
        pass
    finally:
        os.close(fd)


def _parse_manifest(snapshot_dir: Path, snapshot_id: str) -> SnapshotManifest:
    manifest_path = snapshot_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SnapshotVerificationError(f"snapshot {snapshot_id}: manifest.json is missing")
    try:
        raw = manifest_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: cannot read manifest.json: {exc}"
        ) from exc
    try:
        manifest = SnapshotManifest.model_validate(data)
    except ValidationError as exc:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: invalid manifest.json: {exc}"
        ) from exc
    if manifest.snapshot_id != snapshot_id:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: manifest references snapshot_id {manifest.snapshot_id!r}"
        )
    return manifest


def _verify_snapshot_dir(snapshot_dir: Path, snapshot_id: str) -> VerifiedSnapshot:
    if not snapshot_dir.is_dir():
        raise SnapshotVerificationError(f"snapshot {snapshot_id}: directory does not exist")

    manifest = _parse_manifest(snapshot_dir, snapshot_id)
    entries = [entry for entry in manifest.files if entry.path == "statistics.json"]
    if len(entries) != 1:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: manifest must list exactly one statistics.json entry"
        )
    entry = entries[0]
    if manifest.sha256 != entry.sha256:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: manifest sha256 does not match statistics.json entry"
        )

    stats_path = snapshot_dir / "statistics.json"
    if not stats_path.is_file():
        raise SnapshotVerificationError(f"snapshot {snapshot_id}: statistics.json is missing")
    try:
        stats_bytes = stats_path.read_bytes()
    except OSError as exc:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: cannot read statistics.json: {exc}"
        ) from exc

    actual_sha = sha256_hex(stats_bytes)
    if len(stats_bytes) != entry.size:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: statistics.json size mismatch "
            f"(manifest {entry.size}, actual {len(stats_bytes)})"
        )
    if actual_sha != entry.sha256:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: statistics.json sha256 mismatch "
            f"(manifest {entry.sha256}, actual {actual_sha})"
        )

    try:
        statistics = parse_statistics(stats_bytes)
    except StatisticsValidationError as exc:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: statistics.json failed validation: {exc}"
        ) from exc

    if statistics.schema_version != manifest.statistics_schema_version:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: manifest statistics_schema_version "
            f"{manifest.statistics_schema_version} does not match statistics.json "
            f"({statistics.schema_version})"
        )
    if statistics.generated_at != manifest.statistics_generated_at:
        raise SnapshotVerificationError(
            f"snapshot {snapshot_id}: manifest statistics_generated_at does not match statistics.json"
        )
    return VerifiedSnapshot(
        snapshot_id=snapshot_id,
        snapshot_dir=snapshot_dir,
        manifest=manifest,
        statistics=statistics,
        statistics_bytes=stats_bytes,
    )


def verify_snapshot(layout: StorageLayout, snapshot_id: str) -> VerifiedSnapshot:
    """Verify manifest, checksums, size and schema of an existing snapshot."""
    try:
        sid = validate_snapshot_id(snapshot_id)
        snapshot_dir = layout.snapshot_dir(sid)
    except InvalidSnapshotIdError as exc:
        raise SnapshotVerificationError(str(exc)) from exc
    return _verify_snapshot_dir(snapshot_dir, sid)


def build_manifest_payload(
    *,
    snapshot_id: str,
    created_at: str,
    source_url: str,
    document: StatisticsDocument,
    sha256: str,
    size: int,
) -> dict[str, Any]:
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "created_at": created_at,
        "source_url": source_url,
        "statistics_schema_version": document.schema_version,
        "statistics_generated_at": document.generated_at.isoformat(),
        "sha256": sha256,
        "files": [
            {
                "path": "statistics.json",
                "size": size,
                "sha256": sha256,
            }
        ],
    }


def write_snapshot(
    layout: StorageLayout,
    document: StatisticsDocument,
    *,
    source_url: str,
    now: datetime | None = None,
) -> SnapshotInfo:
    """Write a new immutable snapshot via ``incoming/`` and atomic rename.

    Existing snapshots are never overwritten. If a snapshot with the same ID
    and identical content already exists, it is verified and reused.
    """
    now_dt = _to_utc(now or utc_now())
    stats_bytes = canonical_statistics_bytes(document)
    digest = sha256_hex(stats_bytes)
    snapshot_id = make_snapshot_id(now_dt, digest)
    target_dir = layout.snapshot_dir(snapshot_id)

    if target_dir.exists():
        try:
            existing = verify_snapshot(layout, snapshot_id)
        except SnapshotError as exc:
            raise SnapshotError(
                f"snapshot {snapshot_id} already exists but is invalid; refusing to overwrite"
            ) from exc
        if existing.manifest.sha256 == digest and existing.statistics_bytes == stats_bytes:
            logger.info(
                "Reusing existing identical snapshot",
                extra={"snapshot_id": snapshot_id},
            )
            return SnapshotInfo(
                snapshot_id=snapshot_id,
                path=target_dir,
                sha256=digest,
                created_at=utc_iso(existing.manifest.created_at),
                created=False,
                manifest=existing.manifest,
            )
        raise SnapshotError(
            f"snapshot {snapshot_id} already exists with different content; refusing to overwrite"
        )

    layout.snapshots_dir.mkdir(parents=True, exist_ok=True)
    layout.incoming_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = layout.incoming_tmp_dir(snapshot_id)
    if tmp_dir.exists():
        logger.warning(
            "Removing stale temporary snapshot directory",
            extra={"snapshot_id": snapshot_id},
        )
        shutil.rmtree(tmp_dir)

    created_at = utc_iso(now_dt)
    manifest_payload = build_manifest_payload(
        snapshot_id=snapshot_id,
        created_at=created_at,
        source_url=source_url,
        document=document,
        sha256=digest,
        size=len(stats_bytes),
    )
    try:
        SnapshotManifest.model_validate(manifest_payload)
    except ValidationError as exc:  # pragma: no cover - defensive
        raise SnapshotError(f"generated manifest is invalid: {exc}") from exc

    try:
        tmp_dir.mkdir()
        _write_bytes_fsync(tmp_dir / "statistics.json", stats_bytes)
        _write_bytes_fsync(tmp_dir / "manifest.json", canonical_json_bytes(manifest_payload))
        _fsync_dir(tmp_dir)
        _verify_snapshot_dir(tmp_dir, snapshot_id)

        if target_dir.exists():
            raise SnapshotError(
                f"snapshot {snapshot_id} appeared concurrently; refusing to overwrite"
            )
        os.replace(tmp_dir, target_dir)
        _fsync_dir(layout.snapshots_dir)

        try:
            verified = verify_snapshot(layout, snapshot_id)
        except SnapshotError:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise
    except SnapshotError:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    except Exception as exc:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise SnapshotError(f"failed to write snapshot {snapshot_id}: {exc}") from exc

    logger.info(
        "Snapshot written",
        extra={
            "snapshot_id": snapshot_id,
            "bytes": len(stats_bytes),
            "sha256": digest,
        },
    )
    return SnapshotInfo(
        snapshot_id=snapshot_id,
        path=target_dir,
        sha256=digest,
        created_at=created_at,
        created=True,
        manifest=verified.manifest,
    )


def remove_snapshot(layout: StorageLayout, snapshot_id: str) -> None:
    """Remove a snapshot directory (used only for newly written, inactive ones)."""
    try:
        path = layout.snapshot_dir(snapshot_id)
    except InvalidSnapshotIdError as exc:
        raise SnapshotError(str(exc)) from exc
    if path.exists():
        shutil.rmtree(path)
