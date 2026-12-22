from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import FIXED_NOW, FIXTURES_DIR
from portal_pipeline.paths import (
    InvalidSnapshotIdError,
    StorageLayout,
    is_valid_snapshot_id,
    validate_snapshot_id,
)
from portal_pipeline.snapshot import (
    SnapshotError,
    SnapshotVerificationError,
    canonical_json_bytes,
    canonical_statistics_bytes,
    make_snapshot_id,
    remove_snapshot,
    sha256_hex,
    utc_iso,
    verify_snapshot,
    write_snapshot,
)
from portal_pipeline.validate import parse_statistics

SOURCE_URL = "http://localhost:8000/edwoca/export/statistics.json"


@pytest.fixture
def document():
    return parse_statistics((FIXTURES_DIR / "statistics_valid.json").read_bytes())


@pytest.fixture
def layout(tmp_path: Path) -> StorageLayout:
    return StorageLayout(tmp_path / "store")


def _manifest(layout: StorageLayout, snapshot_id: str) -> dict:
    return json.loads((layout.snapshot_dir(snapshot_id) / "manifest.json").read_text(encoding="utf-8"))


def test_canonical_json_is_sorted_utf8_with_trailing_newline() -> None:
    data = {"z": "Übersicht", "a": {"y": 1, "b": [2, 1]}}
    encoded = canonical_json_bytes(data)
    text = encoded.decode("utf-8")
    assert text.endswith("\n")
    assert "Übersicht" in text
    assert "\\u00dc" not in text
    assert text.index('"a"') < text.index('"z"')
    assert text.index('"b"') < text.index('"y"')
    assert json.loads(text) == data
    assert encoded == canonical_json_bytes(data)


def test_canonical_statistics_bytes_is_stable(document) -> None:
    first = canonical_statistics_bytes(document)
    second = canonical_statistics_bytes(document)
    assert first == second
    text = first.decode("utf-8")
    assert text.endswith("\n")
    index_columns = text.index('"columns"')
    index_generated = text.index('"generated_at"')
    index_language = text.index('"language"')
    index_schema = text.index('"schema_version"')
    assert index_columns < index_generated < index_language < index_schema
    assert '"label": "Handschriften"' in text


def test_make_snapshot_id_format_and_hash_prefix() -> None:
    digest = "a1b2c3d4" + "0" * 56
    snapshot_id = make_snapshot_id(FIXED_NOW, digest)
    assert snapshot_id == "20261222T101501Z-a1b2c3d4"
    assert is_valid_snapshot_id(snapshot_id)


def test_utc_iso_normalizes_to_utc_seconds() -> None:
    value = datetime(
        2026, 12, 22, 11, 15, 1, 999999, tzinfo=timezone(timedelta(hours=1))
    )
    assert utc_iso(value) == "2026-12-22T10:15:01+00:00"


def test_write_snapshot_creates_structure_and_manifest(layout: StorageLayout, document) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)

    stats_bytes = canonical_statistics_bytes(document)
    digest = hashlib.sha256(stats_bytes).hexdigest()
    expected_id = f"20261222T101501Z-{digest[:8]}"
    assert info.created is True
    assert info.snapshot_id == expected_id
    assert info.sha256 == digest
    assert info.created_at == "2026-12-22T10:15:01+00:00"
    assert info.manifest.snapshot_id == expected_id

    snapshot_dir = layout.snapshots_dir / expected_id
    assert snapshot_dir.is_dir()
    statistics_path = snapshot_dir / "statistics.json"
    manifest_path = snapshot_dir / "manifest.json"
    assert statistics_path.is_file()
    assert manifest_path.is_file()
    assert statistics_path.read_bytes() == stats_bytes

    # No temporary leftovers; incoming exists.
    assert layout.incoming_dir.is_dir()
    assert list(layout.incoming_dir.iterdir()) == []

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest == {
        "schema_version": 1,
        "snapshot_id": expected_id,
        "created_at": "2026-12-22T10:15:01+00:00",
        "source_url": SOURCE_URL,
        "statistics_schema_version": 2,
        "statistics_generated_at": "2026-12-22T10:15:00+00:00",
        "sha256": digest,
        "files": [
            {
                "path": "statistics.json",
                "size": len(stats_bytes),
                "sha256": digest,
            }
        ],
    }
    assert manifest["files"][0]["size"] == statistics_path.stat().st_size
    assert manifest["files"][0]["sha256"] == hashlib.sha256(
        statistics_path.read_bytes()
    ).hexdigest()


def test_verify_snapshot_returns_manifest_and_statistics(layout: StorageLayout, document) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    verified = verify_snapshot(layout, info.snapshot_id)

    assert verified.snapshot_id == info.snapshot_id
    assert verified.snapshot_dir == info.path
    assert verified.manifest == info.manifest
    assert verified.statistics.to_canonical_dict() == document.to_canonical_dict()
    assert verified.statistics_bytes == canonical_statistics_bytes(document)


def test_second_write_with_same_content_and_timestamp_reuses_snapshot(
    layout: StorageLayout, document
) -> None:
    first = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    manifest_before = (first.path / "manifest.json").read_bytes()
    second = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)

    assert second.created is False
    assert second.snapshot_id == first.snapshot_id
    assert (first.path / "manifest.json").read_bytes() == manifest_before
    assert [entry.name for entry in layout.snapshots_dir.iterdir()] == [first.snapshot_id]


def test_existing_snapshot_with_different_content_is_never_overwritten(
    layout: StorageLayout, document, valid_payload, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed_id = "20261222T101501Z-aaaaaaaa"
    monkeypatch.setattr(
        "portal_pipeline.snapshot.make_snapshot_id", lambda now, digest: fixed_id
    )
    first = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    original_bytes = (first.path / "statistics.json").read_bytes()

    valid_payload["columns"][0]["total"] = 43
    valid_payload["columns"][0]["unlinked"] = 12
    other_document = parse_statistics(json.dumps(valid_payload))
    with pytest.raises(SnapshotError, match="different content"):
        write_snapshot(layout, other_document, source_url=SOURCE_URL, now=FIXED_NOW)

    assert (first.path / "statistics.json").read_bytes() == original_bytes
    assert _manifest(layout, fixed_id)["sha256"] == sha256_hex(original_bytes)


def test_existing_invalid_snapshot_dir_is_not_overwritten(
    layout: StorageLayout, document
) -> None:
    digest = sha256_hex(canonical_statistics_bytes(document))
    snapshot_id = make_snapshot_id(FIXED_NOW, digest)
    broken_dir = layout.snapshot_dir(snapshot_id)
    broken_dir.mkdir(parents=True)
    (broken_dir / "statistics.json").write_text("garbage", encoding="utf-8")

    with pytest.raises(SnapshotError, match="refusing to overwrite"):
        write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    assert (broken_dir / "statistics.json").read_text(encoding="utf-8") == "garbage"


def test_failure_during_atomic_rename_leaves_no_partial_snapshot(
    layout: StorageLayout, document, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_replace(src, dst):
        raise OSError("simulated disk failure")

    monkeypatch.setattr("portal_pipeline.snapshot.os.replace", failing_replace)
    with pytest.raises(SnapshotError, match="failed to write snapshot"):
        write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)

    assert layout.snapshots_dir.is_dir()
    assert list(layout.snapshots_dir.iterdir()) == []
    assert layout.incoming_dir.is_dir()
    assert list(layout.incoming_dir.iterdir()) == []


def test_failure_while_writing_manifest_leaves_no_partial_snapshot(
    layout: StorageLayout, document, monkeypatch: pytest.MonkeyPatch
) -> None:
    from portal_pipeline import snapshot as snapshot_module

    real_write = snapshot_module._write_bytes_fsync

    def failing_write(path: Path, data: bytes) -> None:
        if path.name == "manifest.json":
            raise OSError("simulated write failure")
        real_write(path, data)

    monkeypatch.setattr(snapshot_module, "_write_bytes_fsync", failing_write)
    with pytest.raises(SnapshotError, match="failed to write snapshot"):
        write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)

    assert list(layout.snapshots_dir.iterdir()) == []
    assert list(layout.incoming_dir.iterdir()) == []


def test_stale_temporary_directory_is_cleaned_up(layout: StorageLayout, document) -> None:
    digest = sha256_hex(canonical_statistics_bytes(document))
    snapshot_id = make_snapshot_id(FIXED_NOW, digest)
    stale = layout.incoming_tmp_dir(snapshot_id)
    stale.mkdir(parents=True)
    (stale / "leftover.txt").write_text("stale", encoding="utf-8")

    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    assert info.created is True
    assert not stale.exists()
    assert list(layout.incoming_dir.iterdir()) == []


def test_verify_detects_tampered_statistics_same_size(layout: StorageLayout, document) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    stats_path = info.path / "statistics.json"
    original = stats_path.read_text(encoding="utf-8")
    tampered = original.replace('"total": 42', '"total": 43', 1)
    assert len(tampered.encode("utf-8")) == len(original.encode("utf-8"))
    stats_path.write_text(tampered, encoding="utf-8")

    with pytest.raises(SnapshotVerificationError, match="sha256 mismatch"):
        verify_snapshot(layout, info.snapshot_id)


def test_verify_detects_size_mismatch(layout: StorageLayout, document) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    stats_path = info.path / "statistics.json"
    stats_path.write_bytes(stats_path.read_bytes() + b"\n")
    with pytest.raises(SnapshotVerificationError, match="size mismatch"):
        verify_snapshot(layout, info.snapshot_id)


def test_verify_detects_missing_files(layout: StorageLayout, document) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    (info.path / "statistics.json").unlink()
    with pytest.raises(SnapshotVerificationError, match="statistics.json is missing"):
        verify_snapshot(layout, info.snapshot_id)

    info2 = write_snapshot(
        layout,
        document,
        source_url=SOURCE_URL,
        now=FIXED_NOW + timedelta(seconds=5),
    )
    (info2.path / "manifest.json").unlink()
    with pytest.raises(SnapshotVerificationError, match="manifest.json is missing"):
        verify_snapshot(layout, info2.snapshot_id)


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda m: m.__setitem__("snapshot_id", "other-snapshot"), "references snapshot_id"),
        (lambda m: m.__setitem__("sha256", "0" * 64), "does not match"),
        (
            lambda m: m["files"][0].__setitem__("size", m["files"][0]["size"] + 1),
            "size mismatch",
        ),
        (
            lambda m: m["files"][0].__setitem__("sha256", "f" * 64),
            "does not match",
        ),
        (lambda m: m.__setitem__("files", []), "exactly one"),
        (lambda m: m.__setitem__("schema_version", 2), "schema_version"),
        (lambda m: m.__setitem__("statistics_schema_version", 3), "statistics_schema_version"),
        (
            lambda m: m.__setitem__(
                "statistics_generated_at", "2026-12-22T11:15:00+00:00"
            ),
            "statistics_generated_at",
        ),
    ],
)
def test_verify_detects_manifest_tampering(
    layout: StorageLayout, document, mutate, fragment: str
) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    manifest_path = info.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    mutate(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(SnapshotVerificationError, match=fragment):
        verify_snapshot(layout, info.snapshot_id)


def test_verify_detects_invalid_statistics_content_even_with_matching_hash(
    layout: StorageLayout, tmp_path: Path
) -> None:
    # Build a snapshot whose manifest matches its (invalid) statistics file.
    info_doc = parse_statistics((FIXTURES_DIR / "statistics_valid.json").read_bytes())
    info = write_snapshot(layout, info_doc, source_url=SOURCE_URL, now=FIXED_NOW)
    invalid_bytes = b'{"schema_version": 3}\n'
    digest = sha256_hex(invalid_bytes)
    manifest_path = info.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"] = digest
    manifest["files"][0]["sha256"] = digest
    manifest["files"][0]["size"] = len(invalid_bytes)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (info.path / "statistics.json").write_bytes(invalid_bytes)

    with pytest.raises(SnapshotVerificationError, match="failed validation"):
        verify_snapshot(layout, info.snapshot_id)


@pytest.mark.parametrize("snapshot_id", ["../evil", "a/b", "..", ".", "", "a b", "a$b"])
def test_invalid_snapshot_ids_rejected(layout: StorageLayout, snapshot_id: str) -> None:
    with pytest.raises(InvalidSnapshotIdError):
        validate_snapshot_id(snapshot_id)
    with pytest.raises(InvalidSnapshotIdError):
        layout.snapshot_dir(snapshot_id)
    with pytest.raises(SnapshotVerificationError):
        verify_snapshot(layout, snapshot_id)


def test_validate_snapshot_id_accepts_allowed_characters() -> None:
    for value in ["20261222T101500Z-a1b2c3d4", "abc_DEF-1.2", "a"]:
        assert validate_snapshot_id(value) == value
        assert is_valid_snapshot_id(value)
    assert not is_valid_snapshot_id(None)
    assert not is_valid_snapshot_id(123)
    assert not is_valid_snapshot_id("x" * 129)


def test_remove_snapshot(layout: StorageLayout, document) -> None:
    info = write_snapshot(layout, document, source_url=SOURCE_URL, now=FIXED_NOW)
    remove_snapshot(layout, info.snapshot_id)
    assert not info.path.exists()
    with pytest.raises(SnapshotError):
        remove_snapshot(layout, "../evil")


def test_verify_missing_snapshot_directory(layout: StorageLayout) -> None:
    with pytest.raises(SnapshotVerificationError, match="does not exist"):
        verify_snapshot(layout, "20261222T101501Z-deadbeef")
