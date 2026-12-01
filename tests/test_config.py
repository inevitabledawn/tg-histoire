# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

from pathlib import Path

import pytest

from histoire.config import Config, ConfigError, load_config, read_token
from histoire.events import ControlEvent, MediaAttachment, MessageEvent

TOKEN = "123456:" + "a" * 35


def config_file(tmp_path: Path, extra: str = "") -> Path:
    path = tmp_path / "config.toml"
    path.write_text('token_file = "token"\nowner_id = 123\ndata_dir = "data"\n' + extra)
    return path


def test_config_defaults_and_relative_paths(tmp_path: Path) -> None:
    config = load_config(config_file(tmp_path))
    assert config.token_file == tmp_path / "token"
    assert config.data_dir == tmp_path / "data"
    assert config.retention_days == 30
    assert config.notification_mode == "event_only"
    assert config.media_enabled is False
    assert config.total_budget_bytes == 1024**3
    assert config.free_space_reserve_bytes == 256 * 1024**2
    assert "123" not in repr(config)


@pytest.mark.parametrize(
    "extra",
    [
        'token = "SECRET"',
        "owner_id = 0",
        "owner_id = true",
        "owner_id = -1",
        "owner_id = 9223372036854775808",
        "retention_days = -1",
        "retention_days = true",
        "retention_days = 3651",
        'media_enabled = "true"',
        'notification_mode = "anything"',
        "max_file_bytes = 20971521",
        "poll_batch_size = 101",
        "max_media_jobs = 101",
        "max_notification_jobs = 1001",
        "media_concurrency = 2",
        'token_file = ""',
        'data_dir = ""',
        "connection_cache_seconds = 3601",
    ],
)
def test_invalid_config_is_sanitized(tmp_path: Path, extra: str) -> None:
    # Replace a required key when the case overrides it rather than duplicating TOML keys.
    path = config_file(tmp_path)
    key = extra.partition("=")[0].strip()
    lines = [line for line in path.read_text().splitlines() if not line.startswith(key + " =")]
    path.write_text("\n".join([*lines, extra]))
    with pytest.raises(ConfigError) as error:
        load_config(path)
    assert "SECRET" not in str(error.value)
    assert extra not in str(error.value)


def test_missing_and_malformed_config(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing")
    path = tmp_path / "config.toml"
    for content in ("owner_id = 123", 'token = "PRIVATE_SECRET"\n='):
        path.write_text(content)
        with pytest.raises(ConfigError) as error:
            load_config(path)
        assert "PRIVATE_SECRET" not in str(error.value)


def test_token_read_and_rejection(tmp_path: Path) -> None:
    config = load_config(config_file(tmp_path))
    config.token_file.write_text(TOKEN + "\n")
    assert read_token(config) == TOKEN
    assert TOKEN not in repr(config)
    for content in ("PRIVATE_SECRET", TOKEN + "\nother", "x" * 4097, "é"):
        config.token_file.write_text(content)
        with pytest.raises(ConfigError) as error:
            read_token(config)
        assert content not in str(error.value)
    config.token_file.unlink()
    config.token_file.symlink_to(config_file(tmp_path))
    with pytest.raises(ConfigError):
        read_token(config)


def test_direct_configuration_validation(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        Config(tmp_path / "token", True, tmp_path)
    with pytest.raises(ConfigError):
        Config(tmp_path / "token", 1, tmp_path, total_budget_bytes=1)


def test_event_identity_and_representation_exclude_content() -> None:
    event = MessageEvent(
        1,
        "connection",
        2,
        3,
        4,
        5,
        text="PRIVATE_SECRET",
        media=(MediaAttachment("photo", "FILE_SECRET"),),
    )
    assert "PRIVATE_SECRET" not in repr(event) + event.identity()
    assert "FILE_SECRET" not in repr(event) + event.identity()
    assert event.identity() != MessageEvent(1, "other", 2, 3, 4, 5).identity()
    control = ControlEvent(1, 2, 2, "private", text="PRIVATE_SECRET", callback_data="NONCE")
    assert "PRIVATE_SECRET" not in repr(control) + control.identity()
    assert "NONCE" not in repr(control) + control.identity()


def test_public_backup_recipient_validation(tmp_path: Path) -> None:
    assert (
        Config(tmp_path / "token", 1, tmp_path, backup_recipient="age1public").backup_recipient
        == "age1public"
    )
    for invalid in (123, "AGE-SECRET-KEY-private", "age1white space"):
        with pytest.raises(ConfigError):
            Config(tmp_path / "token", 1, tmp_path, backup_recipient=invalid)


def test_unlimited_retention_keeps_resource_limits(tmp_path: Path) -> None:
    config = load_config(config_file(tmp_path, "retention_days = 0\n"))
    assert config.retention_days == 0
    assert config.total_budget_bytes == 1024**3
    assert config.free_space_reserve_bytes == 256 * 1024**2
    assert config.max_file_bytes == 10 * 1024**2
    with pytest.raises(ConfigError):
        Config(tmp_path / "token", 1, tmp_path, retention_days=0, total_budget_bytes=0)
