"""Orchestration of one pipeline run: fetch, validate, snapshot, activate, prune."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from .activation import (
    ActiveStateError,
    ActivationError,
    LockError,
    StorageLock,
    activate_snapshot,
    read_active_pointer,
)
from .config import ConfigError, PipelineConfig, resolve_token
from .exit_codes import (
    EXIT_CONFIG_ERROR,
    EXIT_FETCH_ERROR,
    EXIT_INTERNAL_ERROR,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_VALIDATION_ERROR,
)
from .fetch import FetchError, fetch_source
from .models import ActivePointer
from .paths import StorageLayout
from .prune import prune_snapshots
from .snapshot import (
    SnapshotError,
    canonical_statistics_bytes,
    remove_snapshot,
    sha256_hex,
    utc_iso,
    utc_now,
    verify_snapshot,
    write_snapshot,
)
from .status import write_status
from .validate import StatisticsValidationError, parse_statistics

logger = logging.getLogger(__name__)


@dataclass
class RunOutcome:
    exit_code: int
    status: str  # "activated" | "unchanged" | "error"
    snapshot_id: str | None = None
    active_snapshot_id: str | None = None
    statistics_sha256: str | None = None
    error: str | None = None
    duration_ms: int = 0
    pruned: tuple[str, ...] = field(default_factory=tuple)


def _elapsed_ms(started: float) -> int:
    return int(round((time.monotonic() - started) * 1000))


def _read_existing_pointer(layout: StorageLayout) -> ActivePointer | None:
    try:
        return read_active_pointer(layout)
    except ActiveStateError as exc:
        logger.warning(
            "Ignoring invalid active.json; treating as no active snapshot",
            extra={"error": str(exc)},
        )
        return None


def _execute_locked(
    config: PipelineConfig,
    layout: StorageLayout,
    *,
    existing_pointer: ActivePointer | None,
    known_active_id: str | None,
    run_at: datetime,
    client: httpx.Client | None,
    sleep: Callable[[float], Any],
    environ: Mapping[str, str] | None,
) -> RunOutcome:
    token = resolve_token(config.source.token_env, environ)
    fetched = fetch_source(
        config.source,
        token=token,
        client=client,
        sleep=sleep,
        environ=environ,
    )

    document = parse_statistics(fetched.data)
    stats_bytes = canonical_statistics_bytes(document)
    digest = sha256_hex(stats_bytes)

    # Idempotency: if the active snapshot already has exactly this content,
    # do not create or activate a new snapshot.
    if existing_pointer is not None:
        try:
            active_verified = verify_snapshot(layout, existing_pointer.snapshot_id)
        except SnapshotError as exc:
            logger.warning(
                "Active snapshot failed verification; creating a new snapshot",
                extra={"snapshot_id": existing_pointer.snapshot_id, "error": str(exc)},
            )
        else:
            if (
                active_verified.manifest.sha256 == digest
                and active_verified.statistics_bytes == stats_bytes
            ):
                logger.info(
                    "Content unchanged; keeping current active snapshot",
                    extra={"snapshot_id": existing_pointer.snapshot_id, "sha256": digest},
                )
                return RunOutcome(
                    exit_code=EXIT_OK,
                    status="unchanged",
                    snapshot_id=existing_pointer.snapshot_id,
                    active_snapshot_id=existing_pointer.snapshot_id,
                    statistics_sha256=digest,
                )

    try:
        snapshot = write_snapshot(
            layout,
            document,
            source_url=fetched.source_url,
            now=run_at,
        )
    except SnapshotError as exc:
        logger.error(
            "Snapshot could not be written",
            extra={"error": str(exc), "active_snapshot_id": known_active_id},
        )
        return RunOutcome(
            exit_code=EXIT_INTERNAL_ERROR,
            status="error",
            active_snapshot_id=known_active_id,
            statistics_sha256=digest,
            error=str(exc),
        )

    try:
        activate_snapshot(layout, snapshot.snapshot_id, now=run_at)
    except (SnapshotError, ActivationError) as exc:
        logger.error(
            "Snapshot activation failed; active.json left unchanged",
            extra={"snapshot_id": snapshot.snapshot_id, "error": str(exc)},
        )
        if snapshot.created:
            try:
                remove_snapshot(layout, snapshot.snapshot_id)
            except SnapshotError as cleanup_exc:  # pragma: no cover - defensive
                logger.warning(
                    "Could not remove unactivated snapshot",
                    extra={"snapshot_id": snapshot.snapshot_id, "error": str(cleanup_exc)},
                )
        return RunOutcome(
            exit_code=EXIT_INTERNAL_ERROR,
            status="error",
            active_snapshot_id=known_active_id,
            statistics_sha256=digest,
            error=str(exc),
        )

    pruned: tuple[str, ...] = ()
    try:
        prune_result = prune_snapshots(
            layout,
            keep_last=config.storage.keep_last,
            active_snapshot_id=snapshot.snapshot_id,
            current_snapshot_id=snapshot.snapshot_id,
            max_age_days=config.storage.max_age_days,
            now=run_at,
        )
        pruned = tuple(prune_result.deleted)
        if pruned:
            logger.info(
                "Pruned old snapshots",
                extra={"snapshot_id": snapshot.snapshot_id, "deleted": list(pruned)},
            )
    except Exception as exc:  # noqa: BLE001 - pruning is post-activation housekeeping
        logger.warning(
            "Snapshot pruning failed after successful activation",
            extra={"snapshot_id": snapshot.snapshot_id, "error": str(exc)},
        )

    return RunOutcome(
        exit_code=EXIT_OK,
        status="activated",
        snapshot_id=snapshot.snapshot_id,
        active_snapshot_id=snapshot.snapshot_id,
        statistics_sha256=digest,
        pruned=pruned,
    )


def run_pipeline(
    config: PipelineConfig,
    *,
    now_fn: Callable[[], datetime] = utc_now,
    client: httpx.Client | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    environ: Mapping[str, str] | None = None,
) -> RunOutcome:
    """Run the complete pipeline once and return a RunOutcome with an exit code."""
    layout = StorageLayout(config.storage.snapshot_dir)
    started = time.monotonic()
    run_at = now_fn()
    run_started_iso = utc_iso(run_at)

    lock = StorageLock(layout)
    try:
        lock.acquire()
    except LockError as exc:
        duration_ms = _elapsed_ms(started)
        logger.error(
            "Pipeline lock is held by another run",
            extra={
                "error": str(exc),
                "duration_ms": duration_ms,
                "exit_code": EXIT_LOCKED,
            },
        )
        return RunOutcome(
            exit_code=EXIT_LOCKED,
            status="error",
            error=str(exc),
            duration_ms=duration_ms,
        )
    except OSError as exc:
        duration_ms = _elapsed_ms(started)
        logger.error(
            "Cannot create storage lock",
            extra={
                "error": str(exc),
                "duration_ms": duration_ms,
                "exit_code": EXIT_INTERNAL_ERROR,
            },
        )
        return RunOutcome(
            exit_code=EXIT_INTERNAL_ERROR,
            status="error",
            error=str(exc),
            duration_ms=duration_ms,
        )

    try:
        existing_pointer = _read_existing_pointer(layout)
        known_active_id = existing_pointer.snapshot_id if existing_pointer else None
        try:
            outcome = _execute_locked(
                config,
                layout,
                existing_pointer=existing_pointer,
                known_active_id=known_active_id,
                run_at=run_at,
                client=client,
                sleep=sleep,
                environ=environ,
            )
        except StatisticsValidationError as exc:
            error = str(exc)
            logger.error(
                "Statistics validation failed; active.json left unchanged",
                extra={"error": error, "active_snapshot_id": known_active_id},
            )
            outcome = RunOutcome(
                exit_code=EXIT_VALIDATION_ERROR,
                status="error",
                active_snapshot_id=known_active_id,
                error=error,
            )
        except ConfigError as exc:
            error = str(exc)
            logger.error("Configuration error", extra={"error": error})
            outcome = RunOutcome(
                exit_code=EXIT_CONFIG_ERROR,
                status="error",
                active_snapshot_id=known_active_id,
                error=error,
            )
        except FetchError as exc:
            error = str(exc)
            logger.error(
                "Fetching export failed; active.json left unchanged",
                extra={"error": error, "active_snapshot_id": known_active_id},
            )
            outcome = RunOutcome(
                exit_code=EXIT_FETCH_ERROR,
                status="error",
                active_snapshot_id=known_active_id,
                error=error,
            )
        except Exception as exc:  # noqa: BLE001 - map unexpected errors to exit 4
            error = f"{type(exc).__name__}: {exc}"
            logger.exception(
                "Unexpected pipeline error; active.json left unchanged",
                extra={"error": error, "active_snapshot_id": known_active_id},
            )
            outcome = RunOutcome(
                exit_code=EXIT_INTERNAL_ERROR,
                status="error",
                active_snapshot_id=known_active_id,
                error=error,
            )

        outcome.duration_ms = _elapsed_ms(started)
        if outcome.exit_code == EXIT_OK:
            logger.info(
                "Pipeline run finished",
                extra={
                    "status": outcome.status,
                    "snapshot_id": outcome.snapshot_id,
                    "duration_ms": outcome.duration_ms,
                    "exit_code": outcome.exit_code,
                },
            )
        else:
            logger.error(
                "Pipeline run failed",
                extra={
                    "status": outcome.status,
                    "snapshot_id": outcome.snapshot_id,
                    "active_snapshot_id": outcome.active_snapshot_id,
                    "duration_ms": outcome.duration_ms,
                    "exit_code": outcome.exit_code,
                    "error": outcome.error,
                },
            )

        write_status(
            layout,
            {
                "last_run_at": run_started_iso,
                "status": outcome.status,
                "exit_code": outcome.exit_code,
                "duration_ms": outcome.duration_ms,
                "snapshot_id": outcome.snapshot_id,
                "active_snapshot_id": outcome.active_snapshot_id,
                "statistics_sha256": outcome.statistics_sha256,
                "error": outcome.error,
            },
        )
        return outcome
    finally:
        lock.release()
