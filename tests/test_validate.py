from __future__ import annotations

import copy
import json
import logging
from typing import Any

import pytest

from portal_pipeline.validate import (
    StatisticsValidationError,
    parse_statistics,
    validate_statistics_data,
)


def _expect_invalid(payload: dict[str, Any], *expected_fragments: str) -> str:
    with pytest.raises(StatisticsValidationError) as excinfo:
        validate_statistics_data(payload)
    message = str(excinfo.value)
    for fragment in expected_fragments:
        assert fragment.lower() in message.lower(), (fragment, message)
    return message


def test_valid_statistics_v2_is_accepted(valid_payload: dict[str, Any]) -> None:
    document = validate_statistics_data(valid_payload)
    assert document.schema_version == 2
    assert document.generated_at.isoformat() == "2026-12-22T10:15:00+00:00"
    assert document.language == "de"
    assert [column.key for column in document.columns] == ["manuscripts", "prints"]
    manuscripts, prints = document.columns
    assert (manuscripts.label, manuscripts.total, manuscripts.linked, manuscripts.unlinked) == (
        "Handschriften",
        42,
        31,
        11,
    )
    assert manuscripts.source_types[0].code == "AUT"
    assert manuscripts.source_types[0].count == 18
    assert manuscripts.source_types[0].linked == 15
    assert (prints.total, prints.linked, prints.unlinked) == (57, 40, 17)


def test_empty_source_types_list_is_accepted(empty_source_types_payload: dict[str, Any]) -> None:
    document = validate_statistics_data(empty_source_types_payload)
    assert all(column.source_types == [] for column in document.columns)
    assert document.columns[1].total == 5


def test_source_types_sum_less_than_total_is_accepted(valid_payload: dict[str, Any]) -> None:
    # total=42 but source_types count sum=18 (records without source_type).
    document = validate_statistics_data(valid_payload)
    manuscripts = document.columns[0]
    assert sum(entry.count for entry in manuscripts.source_types) == 18 < manuscripts.total
    assert sum(entry.linked for entry in manuscripts.source_types) == 15 < manuscripts.linked


def test_multiple_source_types_with_untyped_records_accepted(
    multiple_source_types_payload: dict[str, Any],
) -> None:
    document = validate_statistics_data(multiple_source_types_payload)
    manuscripts, prints = document.columns
    assert sum(entry.count for entry in manuscripts.source_types) == 10 <= 20
    assert sum(entry.linked for entry in manuscripts.source_types) == 7 <= 12
    assert sum(entry.count for entry in prints.source_types) == 15 <= 30
    assert sum(entry.linked for entry in prints.source_types) == 12 <= 25


def test_column_order_is_normalized(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"].reverse()
    document = validate_statistics_data(valid_payload)
    assert [column.key for column in document.columns] == ["manuscripts", "prints"]
    canonical = document.to_canonical_dict()
    assert [column["key"] for column in canonical["columns"]] == ["manuscripts", "prints"]


def test_source_types_summing_exactly_to_total_is_accepted(valid_payload: dict[str, Any]) -> None:
    manuscripts = valid_payload["columns"][0]
    manuscripts["total"] = 18
    manuscripts["linked"] = 15
    manuscripts["unlinked"] = 3
    document = validate_statistics_data(valid_payload)
    assert document.columns[0].total == 18


def test_unknown_fields_are_ignored_with_warning(
    valid_payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    valid_payload["future_top_level"] = {"anything": 1}
    valid_payload["columns"][0]["future_column_field"] = True
    valid_payload["columns"][0]["source_types"][0]["future_source_type_field"] = "x"

    with caplog.at_level(logging.WARNING, logger="portal_pipeline.validate"):
        document = validate_statistics_data(valid_payload)

    canonical = document.to_canonical_dict()
    assert "future_top_level" not in canonical
    assert "future_column_field" not in canonical["columns"][0]
    assert "future_source_type_field" not in canonical["columns"][0]["source_types"][0]

    unknown_fields = {
        getattr(record, "unknown_field", None)
        for record in caplog.records
        if record.levelno == logging.WARNING
    }
    assert "future_top_level" in unknown_fields
    assert "columns[manuscripts].future_column_field" in unknown_fields
    assert "columns[manuscripts].source_types[0].future_source_type_field" in unknown_fields


def test_payload_without_unknown_fields_does_not_warn(
    valid_payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="portal_pipeline.validate"):
        validate_statistics_data(valid_payload)
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


@pytest.mark.parametrize("version", [1, 3, 99, "2", 2.0, True])
def test_unsupported_or_wrongly_typed_schema_version_is_rejected(
    valid_payload: dict[str, Any], version: Any
) -> None:
    valid_payload["schema_version"] = version
    _expect_invalid(valid_payload, "schema_version")


def test_missing_schema_version_is_rejected(valid_payload: dict[str, Any]) -> None:
    del valid_payload["schema_version"]
    _expect_invalid(valid_payload, "schema_version", "required")


def test_missing_generated_at_is_rejected(valid_payload: dict[str, Any]) -> None:
    del valid_payload["generated_at"]
    _expect_invalid(valid_payload, "generated_at", "required")


@pytest.mark.parametrize(
    "value",
    ["not-a-date", "2026-13-40T10:15:00+00:00", "2026-12-22T10:15:00", 12345, None],
)
def test_invalid_generated_at_is_rejected(valid_payload: dict[str, Any], value: Any) -> None:
    valid_payload["generated_at"] = value
    _expect_invalid(valid_payload, "generated_at")


def test_naive_generated_at_is_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["generated_at"] = "2026-12-22T10:15:00"
    _expect_invalid(valid_payload, "generated_at", "timezone")


def test_generated_at_with_z_suffix_is_accepted(valid_payload: dict[str, Any]) -> None:
    valid_payload["generated_at"] = "2026-12-22T10:15:00Z"
    document = validate_statistics_data(valid_payload)
    assert document.generated_at.isoformat() == "2026-12-22T10:15:00+00:00"


def test_missing_language_is_rejected(valid_payload: dict[str, Any]) -> None:
    del valid_payload["language"]
    _expect_invalid(valid_payload, "language", "required")


@pytest.mark.parametrize("value", ["", "   ", None, 3])
def test_invalid_language_is_rejected(valid_payload: dict[str, Any], value: Any) -> None:
    valid_payload["language"] = value
    _expect_invalid(valid_payload, "language")


def test_missing_prints_column_is_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"] = [valid_payload["columns"][0]]
    _expect_invalid(valid_payload, "prints")


def test_missing_manuscripts_column_is_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"] = [valid_payload["columns"][1]]
    _expect_invalid(valid_payload, "manuscripts")


def test_extra_column_is_rejected(valid_payload: dict[str, Any]) -> None:
    extra = copy.deepcopy(valid_payload["columns"][0])
    extra["key"] = "drawings"
    valid_payload["columns"].append(extra)
    _expect_invalid(valid_payload, "drawings", "unexpected")


def test_empty_columns_is_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"] = []
    _expect_invalid(valid_payload, "missing columns")


def test_duplicate_column_keys_are_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"][1]["key"] = "manuscripts"
    _expect_invalid(valid_payload, "duplicate column keys", "manuscripts")


@pytest.mark.parametrize("value", [[], {}, None, "manuscripts"])
def test_columns_not_a_list_is_rejected(valid_payload: dict[str, Any], value: Any) -> None:
    valid_payload["columns"] = value
    _expect_invalid(valid_payload, "columns")


def test_missing_column_label_or_empty_label_is_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"][0]["label"] = "   "
    _expect_invalid(valid_payload, "label")


def test_missing_column_label_is_rejected(valid_payload: dict[str, Any]) -> None:
    del valid_payload["columns"][0]["label"]
    _expect_invalid(valid_payload, "label", "required")


def test_total_must_equal_linked_plus_unlinked(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"][0]["unlinked"] = 10
    message = _expect_invalid(valid_payload, "total", "linked", "unlinked")
    assert "42" in message and "31" in message and "10" in message


def test_invalid_total_fixture_is_rejected() -> None:
    from conftest import load_fixture

    _expect_invalid(load_fixture("statistics_invalid_total.json"), "total", "equal")


@pytest.mark.parametrize("field", ["total", "linked", "unlinked"])
@pytest.mark.parametrize("value", [-1, "5", 5.0, True, None])
def test_column_counts_must_be_non_negative_integers(
    valid_payload: dict[str, Any], field: str, value: Any
) -> None:
    valid_payload["columns"][0][field] = value
    _expect_invalid(valid_payload, field)


def test_linked_must_not_exceed_total(valid_payload: dict[str, Any]) -> None:
    # total == linked + unlinked still holds, but linked > total and unlinked < 0
    # would already fail; use linked > total with unlinked adjusted consistently
    # is impossible, so check the explicit linked<=total message via zero total.
    valid_payload["columns"][0].update({"total": 0, "linked": 1, "unlinked": 0})
    _expect_invalid(valid_payload, "total", "linked")


def test_missing_source_types_is_rejected(valid_payload: dict[str, Any]) -> None:
    del valid_payload["columns"][0]["source_types"]
    _expect_invalid(valid_payload, "source_types", "required")


@pytest.mark.parametrize("value", [None, {}, "AUT", 3])
def test_source_types_must_be_a_list(valid_payload: dict[str, Any], value: Any) -> None:
    valid_payload["columns"][0]["source_types"] = value
    _expect_invalid(valid_payload, "source_types")


@pytest.mark.parametrize("field", ["code", "label", "count", "linked"])
def test_source_type_required_fields(valid_payload: dict[str, Any], field: str) -> None:
    del valid_payload["columns"][0]["source_types"][0][field]
    _expect_invalid(valid_payload, field, "required")


@pytest.mark.parametrize("field", ["code", "label"])
@pytest.mark.parametrize("value", ["", "  ", None, 123])
def test_source_type_code_and_label_must_be_non_empty_strings(
    valid_payload: dict[str, Any], field: str, value: Any
) -> None:
    valid_payload["columns"][0]["source_types"][0][field] = value
    _expect_invalid(valid_payload, field)


@pytest.mark.parametrize("field", ["count", "linked"])
@pytest.mark.parametrize("value", [-1, "3", 3.0, True])
def test_source_type_counts_must_be_non_negative_integers(
    valid_payload: dict[str, Any], field: str, value: Any
) -> None:
    valid_payload["columns"][0]["source_types"][0][field] = value
    _expect_invalid(valid_payload, field)


def test_source_type_linked_must_not_exceed_count(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"][0]["source_types"][0]["linked"] = 19
    valid_payload["columns"][0]["source_types"][0]["count"] = 18
    _expect_invalid(valid_payload, "linked", "count")


def test_duplicate_source_type_codes_are_rejected(valid_payload: dict[str, Any]) -> None:
    duplicate = copy.deepcopy(valid_payload["columns"][0]["source_types"][0])
    duplicate["count"] = 1
    duplicate["linked"] = 1
    valid_payload["columns"][0]["source_types"].append(duplicate)
    _expect_invalid(valid_payload, "duplicate source_type codes", "AUT")


def test_source_type_codes_differing_only_in_case_are_distinct(
    valid_payload: dict[str, Any],
) -> None:
    second = {"code": "aut", "label": "Kopie", "count": 1, "linked": 1}
    valid_payload["columns"][0]["source_types"].append(second)
    document = validate_statistics_data(valid_payload)
    assert [entry.code for entry in document.columns[0].source_types] == ["AUT", "aut"]


def test_source_types_count_sum_greater_than_total_is_rejected(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"][0]["source_types"][0]["count"] = 43
    valid_payload["columns"][0]["source_types"][0]["linked"] = 15
    _expect_invalid(valid_payload, "sum of source_types.count", "total")


def test_source_types_linked_sum_greater_than_linked_is_rejected(
    valid_payload: dict[str, Any],
) -> None:
    # count sum (33) <= total (42), count (33) >= linked (32), but
    # linked sum (32) > column linked (31).
    valid_payload["columns"][0]["source_types"][0]["linked"] = 32
    valid_payload["columns"][0]["source_types"][0]["count"] = 33
    _expect_invalid(valid_payload, "sum of source_types.linked", "linked")


def test_top_level_must_be_object() -> None:
    for value in ([], "x", 1, None, True):
        with pytest.raises(StatisticsValidationError, match="object"):
            validate_statistics_data(value)


def test_parse_valid_bytes() -> None:
    from conftest import FIXTURES_DIR

    raw = (FIXTURES_DIR / "statistics_valid.json").read_bytes()
    document = parse_statistics(raw)
    assert document.columns[0].total == 42


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        (b"", "empty"),
        (b"   \n", "empty"),
        (b"{", "invalid JSON"),
        (b"not json", "invalid JSON"),
        (b"[]", "object"),
        (b"null", "object"),
        (b'{"schema_version": NaN}', "invalid JSON"),
        (b'{"schema_version": Infinity}', "invalid JSON"),
        (b"\xff\xfe", "UTF-8"),
    ],
)
def test_parse_rejects_malformed_payloads(raw: bytes, fragment: str) -> None:
    with pytest.raises(StatisticsValidationError) as excinfo:
        parse_statistics(raw)
    assert fragment.lower() in str(excinfo.value).lower()


def test_parse_error_message_contains_json_location(valid_payload: dict[str, Any]) -> None:
    text = json.dumps(valid_payload)
    broken = text.replace('"language": "de"', '"language": "de",')
    with pytest.raises(StatisticsValidationError) as excinfo:
        parse_statistics(broken)
    assert "line" in str(excinfo.value) and "column" in str(excinfo.value)


def test_canonical_dict_serializes_unicode_without_escaping(valid_payload: dict[str, Any]) -> None:
    valid_payload["columns"][0]["label"] = "Handschriften – Übersicht"
    document = validate_statistics_data(valid_payload)
    canonical = document.to_canonical_dict()
    assert canonical["columns"][0]["label"] == "Handschriften – Übersicht"
