"""Best-effort status.json for monitoring the last pipeline run."""

from __future__ import annotations

import logging
from typing import Any

from .atomic import atomic_write_bytes
from .paths import StorageLayout
from .snapshot import canonical_json_bytes

logger = logging.getLogger(__name__)

STATUS_SCHEMA_VERSION = 1


def write_status(layout: StorageLayout, payload: dict[str, Any]) -> None:
    """Atomically write status.json; failures are logged and swallowed."""
    document = {"schema_version": STATUS_SCHEMA_VERSION, **payload}
    try:
        atomic_write_bytes(layout.status_file, canonical_json_bytes(document))
    except OSError as exc:
        logger.warning(
            "Could not write status.json",
            extra={"path": str(layout.status_file), "error": str(exc)},
        )
