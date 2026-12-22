from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import FIXED_NOW, FIXTURES_DIR, load_fixture, write_config
from portal_pipeline.activation import ActivationError, StorageLock
from portal_pipeline.config import PipelineConfig, load_config
from portal_pipeline.fetch import FetchError
from portal_pipeline.paths import StorageLayout
from portal_pipeline.pipeline import run_pipeline
from portal_pipeline.reader import resolve_active_snapshot, ActiveSnapshotError
from portal_pipeline.snapshot import canonical_statistics_bytes, sha256_hex
from portal_pipeline.validate import parse_statistics


def _config(
    tmp_path: Path,
    source_path: Path | None = None,
    *,
    source_line: str | None = None,
    keep_last: int = 10,
    extra_source: str = "",
) -> PipelineConfig:
    if source_line is None:
        assert source_path is not None
        source_line = f'file = "{source_path.as_posix()}"'
    storage = (
        f'snapshot_dir = "{(tmp_path / "store").as_posix()}"\n'
        f"keep_last = {keep_last}\n"
    )
    path = write_config(
        tmp_path,
        source=source_line + ("\n" + extra_source if extra_source else ""),
        storage=storage,
    )
    return load_config(path, environ={})


def _write_payload(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _http_client(responses: list[httpx.Response], requests: list[httpx.Request]):
    iterator = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return next(iterator)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_run_with_file_source_activates_snapshot(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)

    outcome = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})

    assert outcome.exit_code == 0
    assert outcome.status == "activated"
    assert outcome.snapshot_id is not None
    assert outcome.snapshot_id.startswith("20261222T101501Z-")
    assert outcome.active_snapshot_id == outcome.snapshot_id
    assert outcome.error is None

    active = json.loads(layout.active_file.read_text(encoding="utf-8"))
    assert active["snapshot_id"] == outcome.snapshot_id
    assert active["activated_at"] == "2026-12-22T10:15:01+00:00"
    assert list(layout.incoming_dir.iterdir()) == []

    resolved = resolve_active_snapshot(layout.root)
    assert resolved.snapshot_id == outcome.snapshot_id
    assert resolved.statistics.columns[0].total == 42
    assert resolved.manifest.source_url == source.resolve().as_uri()
    assert outcome.statistics_sha256 == resolved.manifest.sha256

    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["schema_version"] == 1
    assert status["status"] == "activated"
    assert status["exit_code"] == 0
    assert status["snapshot_id"] == outcome.snapshot_id
    assert status["active_snapshot_id"] == outcome.snapshot_id
    assert status["last_run_at"] == "2026-12-22T10:15:01+00:00"
    assert status["error"] is None
    assert isinstance(status["duration_ms"], int)


def test_run_with_http_source_retries_and_records_source_url(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    fixture_bytes = (FIXTURES_DIR / "statistics_valid.json").read_bytes()
    config = _config(
        tmp_path,
        source_line='url = "http://edwoca.test/edwoca/export/statistics.json"\n'
        "max_retries = 2\nbackoff_seconds = 0.25\n",
    )
    layout = StorageLayout(config.storage.snapshot_dir)
    requests: list[httpx.Request] = []
    sleeps: list[float] = []
    responses = [
        httpx.Response(503, content=b"busy"),
        httpx.Response(200, content=fixture_bytes),
    ]
    with _http_client(responses, requests) as client:
        outcome = run_pipeline(
            config,
            now_fn=lambda: FIXED_NOW,
            client=client,
            sleep=sleeps.append,
            environ={},
        )

    assert outcome.exit_code == 0
    assert outcome.status == "activated"
    assert len(requests) == 2
    assert sleeps == [0.25]
    manifest = json.loads(
        (layout.snapshot_dir(outcome.snapshot_id) / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["source_url"] == "http://edwoca.test/edwoca/export/statistics.json"


def test_identical_second_run_is_idempotent(tmp_path: Path, valid_payload: dict[str, Any]) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)

    first = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    assert first.exit_code == 0 and first.status == "activated"
    active_before = layout.active_file.read_bytes()
    snapshots_before = sorted(p.name for p in layout.snapshots_dir.iterdir())

    later = FIXED_NOW + timedelta(hours=2)
    second = run_pipeline(config, now_fn=lambda: later, environ={})

    assert second.exit_code == 0
    assert second.status == "unchanged"
    assert second.snapshot_id == first.snapshot_id
    assert second.active_snapshot_id == first.snapshot_id
    assert layout.active_file.read_bytes() == active_before
    assert sorted(p.name for p in layout.snapshots_dir.iterdir()) == snapshots_before

    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["status"] == "unchanged"
    assert status["exit_code"] == 0
    assert status["snapshot_id"] == first.snapshot_id
    assert status["last_run_at"] == later.isoformat()


def test_invalid_json_returns_exit_1_and_keeps_active(
    tmp_path: Path, valid_payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    first = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    active_before = layout.active_file.read_bytes()

    source.write_text("{ not valid json", encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger="portal_pipeline.pipeline"):
        second = run_pipeline(
            config, now_fn=lambda: FIXED_NOW + timedelta(minutes=5), environ={}
        )

    assert second.exit_code == 1
    assert second.status == "error"
    assert "invalid JSON" in (second.error or "")
    assert second.snapshot_id is None
    assert second.active_snapshot_id == first.snapshot_id
    assert layout.active_file.read_bytes() == active_before
    assert [p.name for p in layout.snapshots_dir.iterdir()] == [first.snapshot_id]
    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["status"] == "error"
    assert status["exit_code"] == 1
    assert "invalid JSON" in status["error"]
    assert any(record.levelno == logging.ERROR for record in caplog.records)


def test_schema_validation_error_returns_exit_1_and_keeps_active(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    active_before = layout.active_file.read_bytes()
    snapshots_before = sorted(p.name for p in layout.snapshots_dir.iterdir())

    valid_payload["schema_version"] = 3
    _write_payload(source, valid_payload)
    outcome = run_pipeline(
        config, now_fn=lambda: FIXED_NOW + timedelta(minutes=5), environ={}
    )

    assert outcome.exit_code == 1
    assert "schema_version" in (outcome.error or "")
    assert layout.active_file.read_bytes() == active_before
    assert sorted(p.name for p in layout.snapshots_dir.iterdir()) == snapshots_before
    assert list(layout.incoming_dir.iterdir()) == []


def test_http_error_returns_exit_2_and_keeps_active(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    file_config = _config(tmp_path, source)
    layout = StorageLayout(file_config.storage.snapshot_dir)
    first = run_pipeline(file_config, now_fn=lambda: FIXED_NOW, environ={})
    active_before = layout.active_file.read_bytes()

    http_config = _config(
        tmp_path,
        source_line='url = "http://edwoca.test/statistics.json"\nmax_retries = 0\n',
    )
    requests: list[httpx.Request] = []
    with _http_client([httpx.Response(404, content=b"nope")], requests) as client:
        outcome = run_pipeline(
            http_config,
            now_fn=lambda: FIXED_NOW + timedelta(minutes=1),
            client=client,
            environ={},
        )

    assert outcome.exit_code == 2
    assert "HTTP 404" in (outcome.error or "")
    assert outcome.active_snapshot_id == first.snapshot_id
    assert layout.active_file.read_bytes() == active_before
    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["exit_code"] == 2


def test_missing_source_file_returns_exit_2(tmp_path: Path) -> None:
    config = _config(tmp_path, tmp_path / "missing.json")
    layout = StorageLayout(config.storage.snapshot_dir)
    outcome = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    assert outcome.exit_code == 2
    assert "not found" in (outcome.error or "")
    assert not layout.active_file.exists()
    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["status"] == "error" and status["exit_code"] == 2


def test_missing_token_env_returns_exit_1_without_request(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        source_line='url = "http://edwoca.test/statistics.json"\ntoken_env = "EDWOCA_TEST_TOKEN"\n',
    )
    requests: list[httpx.Request] = []
    with _http_client([httpx.Response(200, content=b"{}")], requests) as client:
        outcome = run_pipeline(
            config,
            now_fn=lambda: FIXED_NOW,
            client=client,
            environ={},
        )
    assert outcome.exit_code == 1
    assert "EDWOCA_TEST_TOKEN" in (outcome.error or "")
    assert requests == []


def test_locked_run_returns_exit_3_and_leaves_status_untouched(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    first = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    status_before = layout.status_file.read_bytes()
    active_before = layout.active_file.read_bytes()

    with StorageLock(layout):
        outcome = run_pipeline(
            config, now_fn=lambda: FIXED_NOW + timedelta(minutes=1), environ={}
        )

    assert outcome.exit_code == 3
    assert outcome.status == "error"
    assert outcome.snapshot_id is None
    assert layout.status_file.read_bytes() == status_before
    assert layout.active_file.read_bytes() == active_before
    assert [p.name for p in layout.snapshots_dir.iterdir()] == [first.snapshot_id]


def test_activation_failure_keeps_old_active_and_cleans_new_snapshot(
    tmp_path: Path, valid_payload: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    first = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    active_before = layout.active_file.read_bytes()

    valid_payload["columns"][0]["total"] = 43
    valid_payload["columns"][0]["unlinked"] = 12
    _write_payload(source, valid_payload)

    def failing_activate(*args, **kwargs):
        raise ActivationError("simulated activation failure")

    monkeypatch.setattr("portal_pipeline.pipeline.activate_snapshot", failing_activate)
    outcome = run_pipeline(
        config, now_fn=lambda: FIXED_NOW + timedelta(minutes=1), environ={}
    )

    assert outcome.exit_code == 4
    assert outcome.status == "error"
    assert "simulated activation failure" in (outcome.error or "")
    assert layout.active_file.read_bytes() == active_before
    assert [p.name for p in layout.snapshots_dir.iterdir()] == [first.snapshot_id]
    assert list(layout.incoming_dir.iterdir()) == []
    assert resolve_active_snapshot(layout.root).snapshot_id == first.snapshot_id
    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["exit_code"] == 4
    assert status["active_snapshot_id"] == first.snapshot_id


def test_prune_runs_after_successful_activation(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source, keep_last=1)
    layout = StorageLayout(config.storage.snapshot_dir)

    ids: list[str] = []
    for index in range(3):
        valid_payload["columns"][0]["total"] = 42 + index
        valid_payload["columns"][0]["unlinked"] = 11 + index
        _write_payload(source, valid_payload)
        outcome = run_pipeline(
            config,
            now_fn=lambda offset=index: FIXED_NOW + timedelta(minutes=offset),
            environ={},
        )
        assert outcome.exit_code == 0
        assert outcome.status == "activated"
        ids.append(outcome.snapshot_id)
        assert [p.name for p in layout.snapshots_dir.iterdir()] == [outcome.snapshot_id]

    assert len(set(ids)) == 3
    assert ids[1] in outcome.pruned
    assert ids[0] in ids and ids[2] == outcome.snapshot_id


def test_prune_not_called_on_failed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.json"
    source.write_text("{ invalid", encoding="utf-8")
    config = _config(tmp_path, source)
    calls: list[object] = []
    monkeypatch.setattr(
        "portal_pipeline.pipeline.prune_snapshots",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    outcome = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    assert outcome.exit_code == 1
    assert calls == []


def test_prune_failure_does_not_fail_successful_activation(
    tmp_path: Path, valid_payload: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)

    def failing_prune(*args, **kwargs):
        raise RuntimeError("prune boom")

    monkeypatch.setattr("portal_pipeline.pipeline.prune_snapshots", failing_prune)
    outcome = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    assert outcome.exit_code == 0
    assert outcome.status == "activated"
    assert resolve_active_snapshot(layout.root).snapshot_id == outcome.snapshot_id


def test_invalid_active_json_is_replaced_by_successful_run(
    tmp_path: Path, valid_payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    layout.root.mkdir(parents=True)
    layout.active_file.write_text("{ broken", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="portal_pipeline.pipeline"):
        outcome = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})

    assert outcome.exit_code == 0
    assert outcome.status == "activated"
    resolved = resolve_active_snapshot(layout.root)
    assert resolved.snapshot_id == outcome.snapshot_id
    assert any("Ignoring invalid active.json" in record.getMessage() for record in caplog.records)


def test_corrupt_active_snapshot_is_replaced_even_when_content_matches(
    tmp_path: Path, valid_payload: dict[str, Any]
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    first = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    stats_path = layout.statistics_path(first.snapshot_id)
    stats_path.write_bytes(stats_path.read_bytes() + b" ")

    outcome = run_pipeline(
        config, now_fn=lambda: FIXED_NOW + timedelta(minutes=1), environ={}
    )
    assert outcome.exit_code == 0
    assert outcome.status == "activated"
    assert outcome.snapshot_id != first.snapshot_id
    assert resolve_active_snapshot(layout.root).snapshot_id == outcome.snapshot_id


def test_snapshot_failure_returns_exit_4_and_keeps_active(
    tmp_path: Path, valid_payload: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.json"
    _write_payload(source, valid_payload)
    config = _config(tmp_path, source)
    layout = StorageLayout(config.storage.snapshot_dir)
    first = run_pipeline(config, now_fn=lambda: FIXED_NOW, environ={})
    active_before = layout.active_file.read_bytes()

    valid_payload["columns"][0]["total"] = 43
    valid_payload["columns"][0]["unlinked"] = 12
    _write_payload(source, valid_payload)

    from portal_pipeline.snapshot import SnapshotError

    def failing_write(*args, **kwargs):
        raise SnapshotError("disk full")

    monkeypatch.setattr("portal_pipeline.pipeline.write_snapshot", failing_write)
    outcome = run_pipeline(
        config, now_fn=lambda: FIXED_NOW + timedelta(minutes=1), environ={}
    )

    assert outcome.exit_code == 4
    assert "disk full" in (outcome.error or "")
    assert layout.active_file.read_bytes() == active_before
    assert resolve_active_snapshot(layout.root).snapshot_id == first.snapshot_id


def test_token_is_not_written_to_logs_or_status(
    tmp_path: Path, valid_payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    token = "very-secret-pipeline-token"
    fixture_bytes = (FIXTURES_DIR / "statistics_valid.json").read_bytes()
    config = _config(
        tmp_path,
        source_line='url = "http://edwoca.test/statistics.json"\ntoken_env = "PIPELINE_TEST_TOKEN"\n',
    )
    layout = StorageLayout(config.storage.snapshot_dir)
    requests: list[httpx.Request] = []
    with caplog.at_level(logging.DEBUG, logger="portal_pipeline"):
        with _http_client([httpx.Response(200, content=fixture_bytes)], requests) as client:
            outcome = run_pipeline(
                config,
                now_fn=lambda: FIXED_NOW,
                client=client,
                environ={"PIPELINE_TEST_TOKEN": token},
            )

    assert outcome.exit_code == 0
    assert requests[0].headers["Authorization"] == f"Bearer {token}"
    log_text = "\n".join(
        record.getMessage() + str({k: v for k, v in record.__dict__.items() if k not in {"msg", "message"}})
        for record in caplog.records
    )
    status_text = layout.status_file.read_text(encoding="utf-8")
    active_text = layout.active_file.read_text(encoding="utf-8")
    manifest_text = layout.manifest_path(outcome.snapshot_id).read_text(encoding="utf-8")
    for text in (log_text, status_text, active_text, manifest_text):
        assert token not in text
