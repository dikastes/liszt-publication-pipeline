from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import FIXTURES_DIR, load_fixture, write_config
from portal_pipeline.activation import StorageLock
from portal_pipeline.cli import main
from portal_pipeline.paths import StorageLayout


def _run_config(tmp_path: Path, *, source: str | None = None) -> Path:
    if source is None:
        source = 'url = "http://127.0.0.1:9/edwoca/export/statistics.json"\nmax_retries = 0\n'
    storage = (
        f'snapshot_dir = "{(tmp_path / "store").as_posix()}"\n'
        "keep_last = 10\n"
    )
    return write_config(tmp_path, source=source, storage=storage)


def test_help_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    output = capsys.readouterr().out
    assert "portal-publish" in output
    assert "run" in output

    assert main(["--version"]) == 0
    assert "0.1.0" in capsys.readouterr().out

    assert main(["run", "--help"]) == 0
    run_help = capsys.readouterr().out
    assert "--config" in run_help
    assert "--source-file" in run_help
    assert "--log-format" in run_help


@pytest.mark.parametrize("argv", [[], ["unknown-command"], ["run"], ["run", "--bogus"]])
def test_usage_errors_return_exit_1(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert "error" in captured.err.lower()


def test_file_run_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    source = FIXTURES_DIR / "statistics_valid.json"

    exit_code = main(
        ["run", "--config", str(config), "--source-file", str(source)]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Pipeline run finished" in captured.err
    assert "snapshot_id=" in captured.err
    assert "duration_ms=" in captured.err

    layout = StorageLayout(tmp_path / "store")
    active = json.loads(layout.active_file.read_text(encoding="utf-8"))
    snapshot_id = active["snapshot_id"]
    assert (layout.snapshot_dir(snapshot_id) / "manifest.json").is_file()
    assert (layout.snapshot_dir(snapshot_id) / "statistics.json").is_file()
    assert layout.status_file.is_file()


def test_second_cli_run_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    source = FIXTURES_DIR / "statistics_valid.json"
    args = ["run", "--config", str(config), "--source-file", str(source)]

    assert main(args) == 0
    capsys.readouterr()
    layout = StorageLayout(tmp_path / "store")
    active_before = layout.active_file.read_bytes()

    assert main(args) == 0
    captured = capsys.readouterr()
    assert "unchanged" in captured.err
    assert layout.active_file.read_bytes() == active_before
    assert len(list(layout.snapshots_dir.iterdir())) == 1
    status = json.loads(layout.status_file.read_text(encoding="utf-8"))
    assert status["status"] == "unchanged"
    assert status["exit_code"] == 0


def test_cli_validation_error_returns_exit_1_and_keeps_active(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    valid_source = FIXTURES_DIR / "statistics_valid.json"
    assert (
        main(["run", "--config", str(config), "--source-file", str(valid_source)])
        == 0
    )
    capsys.readouterr()
    layout = StorageLayout(tmp_path / "store")
    active_before = layout.active_file.read_bytes()

    invalid_source = tmp_path / "invalid.json"
    shutil.copy(FIXTURES_DIR / "statistics_invalid_total.json", invalid_source)
    exit_code = main(
        ["run", "--config", str(config), "--source-file", str(invalid_source)]
    )
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "validation failed" in captured.err
    assert "total" in captured.err
    assert "Pipeline run failed" in captured.err
    assert layout.active_file.read_bytes() == active_before


def test_cli_missing_source_file_returns_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    exit_code = main(
        [
            "run",
            "--config",
            str(config),
            "--source-file",
            str(tmp_path / "does-not-exist.json"),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "not found" in captured.err


def test_cli_missing_config_returns_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = main(["run", "--config", str(tmp_path / "missing.toml")])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Configuration error" in captured.err


def test_cli_lock_returns_exit_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    layout = StorageLayout(tmp_path / "store")
    with StorageLock(layout):
        exit_code = main(
            [
                "run",
                "--config",
                str(config),
                "--source-file",
                str(FIXTURES_DIR / "statistics_valid.json"),
            ]
        )
    captured = capsys.readouterr()
    assert exit_code == 3
    assert "lock" in captured.err.lower()
    assert not layout.active_file.exists()
    assert not layout.status_file.exists()


def test_cli_json_logs_are_machine_readable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    exit_code = main(
        [
            "run",
            "--config",
            str(config),
            "--source-file",
            str(FIXTURES_DIR / "statistics_valid.json"),
            "--log-format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert lines
    records = [json.loads(line) for line in lines]
    finished = [record for record in records if record["message"] == "Pipeline run finished"]
    assert len(finished) == 1
    record = finished[0]
    assert record["level"] == "INFO"
    assert record["exit_code"] == 0
    assert record["duration_ms"] >= 0
    assert record["snapshot_id"]
    assert record["timestamp"].endswith("Z")


def test_cli_source_file_overrides_unreachable_config_url(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _run_config(tmp_path)
    exit_code = main(
        [
            "run",
            "--config",
            str(config),
            "--source-file",
            str(FIXTURES_DIR / "statistics_valid.json"),
        ]
    )
    assert exit_code == 0
    capsys.readouterr()


def test_cli_http_source_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = (FIXTURES_DIR / "statistics_valid.json").read_bytes()
    received_headers: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            received_headers.append(dict(self.headers.items()))
            if self.path != "/edwoca/export/statistics.json":
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/edwoca/export/statistics.json"
        config = _run_config(
            tmp_path,
            source=f'url = "{url}"\nmax_retries = 1\nbackoff_seconds = 0.01\n',
        )
        exit_code = main(["run", "--config", str(config)])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert exit_code == 0
    capsys.readouterr()
    layout = StorageLayout(tmp_path / "store")
    active = json.loads(layout.active_file.read_text(encoding="utf-8"))
    manifest = json.loads(
        (layout.snapshot_dir(active["snapshot_id"]) / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["source_url"] == url
    assert len(received_headers) == 1
    assert "Authorization" not in received_headers[0]


def test_cli_http_500_returns_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/statistics.json"
        config = _run_config(
            tmp_path,
            source=f'url = "{url}"\nmax_retries = 1\nbackoff_seconds = 0.01\n',
        )
        exit_code = main(["run", "--config", str(config)])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "HTTP 500" in captured.err
