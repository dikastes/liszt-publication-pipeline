from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_config
from portal_pipeline.config import (
    ENV_KEEP_LAST,
    ENV_SNAPSHOT_DIR,
    ENV_SOURCE_FILE,
    ENV_SOURCE_URL,
    ConfigError,
    load_config,
    resolve_token,
)


def test_load_config_with_url_and_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "pipeline.toml"
    config_path.write_text(
        '[source]\nurl = "http://localhost:8000/edwoca/export/statistics.json"\n\n'
        '[storage]\nsnapshot_dir = "../typo3-project/var/portal-export"\n',
        encoding="utf-8",
    )
    config = load_config(config_path, environ={})

    assert config.source.url == "http://localhost:8000/edwoca/export/statistics.json"
    assert config.source.file is None
    assert config.source.timeout_seconds == 30.0
    assert config.source.max_retries == 3
    assert config.source.backoff_seconds == 0.5
    assert config.source.token_env is None
    assert config.storage.snapshot_dir == (
        tmp_path / "../typo3-project/var/portal-export"
    ).resolve()
    assert config.storage.keep_last == 10
    assert config.storage.max_age_days is None
    assert config.config_path == config_path.resolve()


def test_load_config_with_all_options_and_relative_file_source(tmp_path: Path) -> None:
    fixture = tmp_path / "fixtures" / "statistics.json"
    fixture.parent.mkdir()
    fixture.write_text("{}", encoding="utf-8")
    config_path = tmp_path / "pipeline.toml"
    config_path.write_text(
        "[source]\n"
        'file = "fixtures/statistics.json"\n'
        "timeout_seconds = 12.5\n"
        "max_retries = 0\n"
        "backoff_seconds = 0\n"
        'token_env = "EDWOCA_EXPORT_TOKEN"\n\n'
        "[storage]\n"
        'snapshot_dir = "var/export"\n'
        "keep_last = 3\n"
        "max_age_days = 14\n",
        encoding="utf-8",
    )
    config = load_config(config_path, environ={})

    assert config.source.url is None
    assert config.source.file == fixture.resolve()
    assert config.source.timeout_seconds == 12.5
    assert config.source.max_retries == 0
    assert config.source.backoff_seconds == 0.0
    assert config.source.token_env == "EDWOCA_EXPORT_TOKEN"
    assert config.storage.snapshot_dir == (tmp_path / "var/export").resolve()
    assert config.storage.keep_last == 3
    assert config.storage.max_age_days == 14
    assert config.source.description_url == fixture.resolve().as_uri()


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml", environ={})


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "pipeline.toml"
    path.write_text("[source\nurl = ", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(path, environ={})


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("", "missing [source]"),
        ('[source]\nurl = "http://x.test/a"\n', "missing [storage]"),
        ('[storage]\nsnapshot_dir = "x"\n', "missing [source]"),
        (
            '[source]\nurl = "http://x.test/a"\n[storage]\nsnapshot_dir = "x"\n[other]\nx = 1\n',
            "unknown key",
        ),
        (
            '[source]\nurl = "http://x.test/a"\ntimeout_second = 3\n'
            '[storage]\nsnapshot_dir = "x"\n',
            "timeout_second",
        ),
        (
            '[source]\nurl = "http://x.test/a"\n[storage]\nsnapshot_dir = "x"\nkeep = 2\n',
            "keep",
        ),
    ],
)
def test_structural_config_errors(tmp_path: Path, text: str, fragment: str) -> None:
    import re

    path = tmp_path / "pipeline.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=re.escape(fragment)):
        load_config(path, environ={})


def test_both_url_and_file_rejected(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        source='url = "http://x.test/a"\nfile = "local.json"',
    )
    with pytest.raises(ConfigError, match="not both"):
        load_config(path, environ={})


def test_neither_url_nor_file_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, source="timeout_seconds = 5")
    with pytest.raises(ConfigError, match="missing source"):
        load_config(path, environ={})


def test_missing_snapshot_dir_rejected(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        source='url = "http://x.test/a"',
        storage="keep_last = 2",
    )
    with pytest.raises(ConfigError, match="snapshot_dir"):
        load_config(path, environ={})


@pytest.mark.parametrize(
    "url",
    ["ftp://example.test/a", "example.test/a", "http://", "https:///path", "http://x.test/a b"],
)
def test_invalid_url_rejected(tmp_path: Path, url: str) -> None:
    path = write_config(tmp_path, source=f'url = "{url}"')
    with pytest.raises(ConfigError, match="url|URL"):
        load_config(path, environ={})


@pytest.mark.parametrize(
    ("line", "fragment"),
    [
        ("timeout_seconds = 0", "timeout_seconds"),
        ("timeout_seconds = -1", "timeout_seconds"),
        ("timeout_seconds = true", "timeout_seconds"),
        ('timeout_seconds = "30"', "timeout_seconds"),
        ("max_retries = -1", "max_retries"),
        ("max_retries = 1.5", "max_retries"),
        ("max_retries = true", "max_retries"),
        ("backoff_seconds = -0.1", "backoff_seconds"),
        ("backoff_seconds = inf", "backoff_seconds"),
        ("backoff_seconds = nan", "backoff_seconds"),
        ("timeout_seconds = inf", "timeout_seconds"),
        ("timeout_seconds = nan", "timeout_seconds"),
        ('backoff_seconds = "fast"', "backoff_seconds"),
        ('token_env = ""', "token_env"),
        ("token_env = 5", "token_env"),
        ('url = ""', "url"),
    ],
)
def test_invalid_source_values_rejected(tmp_path: Path, line: str, fragment: str) -> None:
    source = f'url = "http://x.test/a"\n{line}' if not line.startswith("url") else line
    path = write_config(tmp_path, source=source)
    with pytest.raises(ConfigError, match=fragment):
        load_config(path, environ={})


@pytest.mark.parametrize(
    ("line", "fragment"),
    [
        ("keep_last = 0", "keep_last"),
        ("keep_last = -2", "keep_last"),
        ("keep_last = 1.5", "keep_last"),
        ("keep_last = true", "keep_last"),
        ("max_age_days = 0", "max_age_days"),
        ("max_age_days = -1", "max_age_days"),
        ('max_age_days = "7"', "max_age_days"),
        ('snapshot_dir = ""', "snapshot_dir"),
        ("snapshot_dir = 5", "snapshot_dir"),
    ],
)
def test_invalid_storage_values_rejected(tmp_path: Path, line: str, fragment: str) -> None:
    if line.startswith("snapshot_dir"):
        storage = line
    else:
        storage = f'snapshot_dir = "{(tmp_path / "store").as_posix()}"\n{line}'
    path = write_config(tmp_path, source='url = "http://x.test/a"', storage=storage)
    with pytest.raises(ConfigError, match=fragment):
        load_config(path, environ={})


def test_environment_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    env = {
        ENV_SOURCE_URL: "https://env.test/statistics.json",
        ENV_SNAPSHOT_DIR: "env-store",
        ENV_KEEP_LAST: "4",
    }
    config = load_config(path, environ=env)
    assert config.source.url == "https://env.test/statistics.json"
    assert config.source.file is None
    assert config.storage.snapshot_dir == (cwd / "env-store").resolve()
    assert config.storage.keep_last == 4


def test_environment_file_overrides_configured_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "local.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(cwd)
    config = load_config(path, environ={ENV_SOURCE_FILE: "local.json"})
    assert config.source.url is None
    assert config.source.file == (cwd / "local.json").resolve()


def test_environment_url_and_file_together_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    env = {ENV_SOURCE_URL: "http://env.test/a", ENV_SOURCE_FILE: "local.json"}
    with pytest.raises(ConfigError, match="not both"):
        load_config(path, environ=env)


def test_environment_invalid_url_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    with pytest.raises(ConfigError, match="http"):
        load_config(path, environ={ENV_SOURCE_URL: "file:///etc/passwd"})


def test_environment_invalid_keep_last_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    with pytest.raises(ConfigError, match="integer"):
        load_config(path, environ={ENV_KEEP_LAST: "many"})
    with pytest.raises(ConfigError, match=">= 1"):
        load_config(path, environ={ENV_KEEP_LAST: "0"})


def test_cli_source_file_override_beats_environment(tmp_path: Path) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    local = tmp_path / "override.json"
    local.write_text("{}", encoding="utf-8")
    config = load_config(
        path,
        source_file_override=local,
        environ={ENV_SOURCE_URL: "http://env.test/a"},
    )
    assert config.source.url is None
    assert config.source.file == local.resolve()


def test_cli_source_override_conflicts(tmp_path: Path) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    with pytest.raises(ConfigError, match="either"):
        load_config(
            path,
            source_file_override="local.json",
            source_url_override="http://other.test/a",
            environ={},
        )


def test_cli_storage_overrides(tmp_path: Path) -> None:
    path = write_config(tmp_path, source='url = "http://config.test/a"')
    config = load_config(
        path,
        snapshot_dir_override=tmp_path / "other-store",
        keep_last_override=2,
        environ={},
    )
    assert config.storage.snapshot_dir == (tmp_path / "other-store").resolve()
    assert config.storage.keep_last == 2
    with pytest.raises(ConfigError, match=">= 1"):
        load_config(path, keep_last_override=0, environ={})


def test_resolve_token() -> None:
    assert resolve_token(None) is None
    assert resolve_token("MY_TOKEN", {"MY_TOKEN": "abc"}) == "abc"
    with pytest.raises(ConfigError, match="MY_TOKEN"):
        resolve_token("MY_TOKEN", {})
    with pytest.raises(ConfigError, match="MY_TOKEN"):
        resolve_token("MY_TOKEN", {"MY_TOKEN": ""})
