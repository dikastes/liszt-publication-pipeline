"""Pydantic models for statistics payloads, manifests and active pointers."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from .paths import validate_snapshot_id

SUPPORTED_SCHEMA_VERSION = 2
EXPECTED_COLUMN_KEYS = ("manuscripts", "prints")
MANIFEST_SCHEMA_VERSION = 1
ACTIVE_SCHEMA_VERSION = 1

NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def _ensure_not_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty")
    return value


def _ensure_aware(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(f"{field_name} must include a timezone offset")
    return value


class SourceTypeStatistics(BaseModel):
    """One ``source_types`` entry of a column."""

    model_config = ConfigDict(extra="ignore")

    code: StrictStr
    label: StrictStr
    count: NonNegativeInt
    linked: NonNegativeInt

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        return _ensure_not_blank(value, "code")

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return _ensure_not_blank(value, "label")

    @model_validator(mode="after")
    def _validate_linked(self) -> SourceTypeStatistics:
        if self.linked > self.count:
            raise ValueError(
                f"source_type {self.code!r}: linked ({self.linked}) must not exceed count ({self.count})"
            )
        return self


class ColumnStatistics(BaseModel):
    """One column (``manuscripts`` or ``prints``) of ``statistics.json``."""

    model_config = ConfigDict(extra="ignore")

    key: StrictStr
    label: StrictStr
    total: NonNegativeInt
    linked: NonNegativeInt
    unlinked: NonNegativeInt
    source_types: list[SourceTypeStatistics]

    @field_validator("key")
    @classmethod
    def _validate_key(cls, value: str) -> str:
        return _ensure_not_blank(value, "key")

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return _ensure_not_blank(value, "label")

    @model_validator(mode="after")
    def _validate_counts(self) -> ColumnStatistics:
        if self.total != self.linked + self.unlinked:
            raise ValueError(
                f"column {self.key!r}: total ({self.total}) must equal "
                f"linked ({self.linked}) + unlinked ({self.unlinked})"
            )
        if self.linked > self.total:
            raise ValueError(
                f"column {self.key!r}: linked ({self.linked}) must not exceed total ({self.total})"
            )

        codes = [entry.code for entry in self.source_types]
        duplicates = sorted({code for code in codes if codes.count(code) > 1})
        if duplicates:
            raise ValueError(
                f"column {self.key!r}: duplicate source_type codes: {', '.join(duplicates)}"
            )

        sum_count = sum(entry.count for entry in self.source_types)
        if sum_count > self.total:
            raise ValueError(
                f"column {self.key!r}: sum of source_types.count ({sum_count}) "
                f"must not exceed total ({self.total})"
            )
        sum_linked = sum(entry.linked for entry in self.source_types)
        if sum_linked > self.linked:
            raise ValueError(
                f"column {self.key!r}: sum of source_types.linked ({sum_linked}) "
                f"must not exceed linked ({self.linked})"
            )
        return self

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "total": self.total,
            "linked": self.linked,
            "unlinked": self.unlinked,
            "source_types": [
                {
                    "code": entry.code,
                    "label": entry.label,
                    "count": entry.count,
                    "linked": entry.linked,
                }
                for entry in self.source_types
            ],
        }


class StatisticsDocument(BaseModel):
    """Validated ``statistics.json`` (schema version 2)."""

    model_config = ConfigDict(extra="ignore")

    schema_version: StrictInt
    generated_at: datetime
    language: StrictStr
    columns: list[ColumnStatistics]

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if value != SUPPORTED_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported schema_version {value}; supported version: {SUPPORTED_SCHEMA_VERSION}"
            )
        return value

    @field_validator("generated_at", mode="before")
    @classmethod
    def _validate_generated_at_type(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("generated_at must be an ISO 8601 string")
        return value

    @field_validator("generated_at")
    @classmethod
    def _validate_generated_at(cls, value: datetime) -> datetime:
        return _ensure_aware(value, "generated_at")

    @field_validator("language")
    @classmethod
    def _validate_language(cls, value: str) -> str:
        return _ensure_not_blank(value, "language")

    @model_validator(mode="after")
    def _validate_columns(self) -> StatisticsDocument:
        keys = [column.key for column in self.columns]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            raise ValueError(f"duplicate column keys: {', '.join(duplicates)}")

        expected = set(EXPECTED_COLUMN_KEYS)
        missing = [key for key in EXPECTED_COLUMN_KEYS if key not in keys]
        unexpected = [key for key in keys if key not in expected]
        if missing or unexpected:
            parts = []
            if missing:
                parts.append(f"missing columns: {', '.join(missing)}")
            if unexpected:
                parts.append(f"unexpected columns: {', '.join(unexpected)}")
            raise ValueError(
                f"columns must contain exactly {', '.join(EXPECTED_COLUMN_KEYS)}; " + "; ".join(parts)
            )

        order = {key: index for index, key in enumerate(EXPECTED_COLUMN_KEYS)}
        self.columns = sorted(self.columns, key=lambda column: order[column.key])
        return self

    def to_canonical_dict(self) -> dict[str, Any]:
        """Plain JSON-compatible dict with normalized column order."""
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at.isoformat(),
            "language": self.language,
            "columns": [column.to_canonical_dict() for column in self.columns],
        }


class ManifestFileEntry(BaseModel):
    """One file entry inside ``manifest.json``."""

    model_config = ConfigDict(extra="ignore")

    path: StrictStr
    size: NonNegativeInt
    sha256: Sha256Hex

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if not value or value.startswith("/") or "\\" in value or ".." in value.split("/"):
            raise ValueError(f"invalid manifest file path: {value!r}")
        return value


class SnapshotManifest(BaseModel):
    """Validated ``manifest.json`` of a snapshot."""

    model_config = ConfigDict(extra="ignore")

    schema_version: StrictInt
    snapshot_id: StrictStr
    created_at: datetime
    source_url: StrictStr
    statistics_schema_version: StrictInt
    statistics_generated_at: datetime
    sha256: Sha256Hex
    files: list[ManifestFileEntry]

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if value != MANIFEST_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported manifest schema_version {value}; "
                f"supported version: {MANIFEST_SCHEMA_VERSION}"
            )
        return value

    @field_validator("snapshot_id")
    @classmethod
    def _validate_snapshot_id(cls, value: str) -> str:
        return validate_snapshot_id(value)

    @field_validator("created_at", "statistics_generated_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime, info: Any) -> datetime:
        return _ensure_aware(value, info.field_name)

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: str) -> str:
        return _ensure_not_blank(value, "source_url")


class ActivePointer(BaseModel):
    """Validated ``active.json`` semantics."""

    model_config = ConfigDict(extra="ignore")

    schema_version: StrictInt
    snapshot_id: StrictStr
    manifest: StrictStr
    activated_at: datetime

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if value != ACTIVE_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported active.json schema_version {value}; "
                f"supported version: {ACTIVE_SCHEMA_VERSION}"
            )
        return value

    @field_validator("snapshot_id")
    @classmethod
    def _validate_snapshot_id(cls, value: str) -> str:
        return validate_snapshot_id(value)

    @field_validator("manifest")
    @classmethod
    def _validate_manifest_path(cls, value: str) -> str:
        expected_prefix = "snapshots/"
        if not value.startswith(expected_prefix) or not value.endswith("/manifest.json"):
            raise ValueError("manifest must have the form snapshots/<snapshot-id>/manifest.json")
        return value

    @field_validator("activated_at")
    @classmethod
    def _validate_activated_at(cls, value: datetime) -> datetime:
        return _ensure_aware(value, "activated_at")

    @model_validator(mode="after")
    def _validate_consistency(self) -> ActivePointer:
        expected = f"snapshots/{self.snapshot_id}/manifest.json"
        if self.manifest != expected:
            raise ValueError(
                f"manifest path {self.manifest!r} does not reference snapshot_id {self.snapshot_id!r}"
            )
        return self
