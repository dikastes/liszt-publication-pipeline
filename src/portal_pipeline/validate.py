"""Parsing and schema validation of the Edwoca ``statistics.json`` payload."""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import ValidationError

from .models import ColumnStatistics, SourceTypeStatistics, StatisticsDocument

logger = logging.getLogger(__name__)

_TOP_LEVEL_FIELDS = set(StatisticsDocument.model_fields)
_COLUMN_FIELDS = set(ColumnStatistics.model_fields)
_SOURCE_TYPE_FIELDS = set(SourceTypeStatistics.model_fields)


class StatisticsValidationError(ValueError):
    """Raised when a statistics payload is malformed or violates schema v2."""


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant {value!r}")


def _format_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def collect_unknown_fields(data: dict[str, Any]) -> list[str]:
    """Return dotted paths of all unknown fields in a raw statistics object."""
    unknown: list[str] = []
    for key in data:
        if key not in _TOP_LEVEL_FIELDS:
            unknown.append(str(key))

    columns = data.get("columns")
    if not isinstance(columns, list):
        return unknown
    for index, column in enumerate(columns):
        if not isinstance(column, dict):
            continue
        column_label: str | int = index
        if isinstance(column.get("key"), str):
            column_label = column["key"]
        for key in column:
            if key not in _COLUMN_FIELDS:
                unknown.append(f"columns[{column_label}].{key}")
        source_types = column.get("source_types")
        if isinstance(source_types, list):
            for entry_index, entry in enumerate(source_types):
                if not isinstance(entry, dict):
                    continue
                for key in entry:
                    if key not in _SOURCE_TYPE_FIELDS:
                        unknown.append(f"columns[{column_label}].source_types[{entry_index}].{key}")
    return unknown


def validate_statistics_data(data: Any) -> StatisticsDocument:
    """Validate an already parsed JSON value against schema v2.

    Unknown fields are ignored for forward compatibility and logged as
    warnings so they are not silently misinterpreted.
    """
    if not isinstance(data, dict):
        raise StatisticsValidationError(
            f"top-level JSON value must be an object, got {_format_type_name(data)}"
        )

    for field_path in collect_unknown_fields(data):
        logger.warning(
            "Unknown field in statistics payload ignored",
            extra={"unknown_field": field_path},
        )

    try:
        return StatisticsDocument.model_validate(data)
    except ValidationError as exc:
        messages: list[str] = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error["loc"]) or "<root>"
            message = error["msg"].removeprefix("Value error, ")
            messages.append(f"{location}: {message}")
        raise StatisticsValidationError(
            "statistics.json validation failed: " + "; ".join(messages)
        ) from exc


def parse_statistics(raw: bytes | str) -> StatisticsDocument:
    """Decode, parse and validate a raw ``statistics.json`` payload."""
    if isinstance(raw, bytes):
        if not raw.strip():
            raise StatisticsValidationError("statistics payload is empty")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StatisticsValidationError(
                f"statistics payload is not valid UTF-8: {exc}"
            ) from exc
    elif isinstance(raw, str):
        text = raw
    else:
        raise StatisticsValidationError(
            f"statistics payload must be bytes or str, got {type(raw).__name__}"
        )

    if not text.strip():
        raise StatisticsValidationError("statistics payload is empty")

    try:
        data = json.loads(text, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as exc:
        raise StatisticsValidationError(
            f"invalid JSON in statistics payload: {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})"
        ) from exc
    except ValueError as exc:
        raise StatisticsValidationError(f"invalid JSON in statistics payload: {exc}") from exc

    return validate_statistics_data(data)
