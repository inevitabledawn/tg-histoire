# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Strict local startup configuration; credentials never appear in errors."""

import os
import re
import stat
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

type NotificationMode = Literal["off", "event_only", "full_text"]


class ConfigError(ValueError):
    """A sanitized startup configuration failure."""


@dataclass(frozen=True, slots=True)
class Config:
    token_file: Path = field(repr=False)
    owner_id: int = field(repr=False)
    data_dir: Path
    backup_recipient: str | None = None
    retention_days: int = 30
    notification_mode: NotificationMode = "event_only"
    media_enabled: bool = False
    total_budget_bytes: int = 1024**3
    free_space_reserve_bytes: int = 256 * 1024**2
    max_file_bytes: int = 10 * 1024**2
    media_concurrency: int = 1
    max_media_jobs: int = 100
    max_notification_jobs: int = 1000
    connection_cache_seconds: int = 60
    poll_batch_size: int = 20

    def __post_init__(self) -> None:
        for name in ("token_file", "data_dir"):
            if not isinstance(getattr(self, name), Path):
                raise ConfigError("Configuration paths must be filesystem paths")
        for item in fields(self):
            if item.name in {
                "token_file",
                "data_dir",
                "notification_mode",
                "media_enabled",
                "backup_recipient",
            }:
                continue
            value = getattr(self, item.name)
            minimum = 0 if item.name == "retention_days" else 1
            if type(value) is not int or not minimum <= value <= 2**63 - 1:
                raise ConfigError("Configuration integer is outside the supported bounds")
        if self.backup_recipient is not None and (
            not isinstance(self.backup_recipient, str)
            or not self.backup_recipient.startswith("age1")
            or len(self.backup_recipient) > 256
            or any(c.isspace() for c in self.backup_recipient)
        ):
            raise ConfigError("Invalid backup recipient")
        if self.notification_mode not in ("off", "event_only", "full_text"):
            raise ConfigError("Invalid notification mode")
        if type(self.media_enabled) is not bool:
            raise ConfigError("Media preference must be a boolean")
        if self.retention_days > 3650:
            raise ConfigError("Retention exceeds ten years")
        if self.max_file_bytes > 20 * 1024**2 or self.max_file_bytes > self.total_budget_bytes:
            raise ConfigError("Per-file limit exceeds the archive or hosted API limit")
        if self.media_concurrency != 1 or self.max_media_jobs > 100:
            raise ConfigError("Media worker limits exceed supported bounds")
        if self.max_notification_jobs > 1000 or self.poll_batch_size > 100:
            raise ConfigError("Queue or polling limits exceed supported bounds")
        if self.connection_cache_seconds > 3600:
            raise ConfigError("Connection cache interval exceeds one hour")


def _load_values(path: Path, *, multi: bool = False) -> dict[str, Any]:
    """Load a flat TOML file, resolving relative paths beside that file."""
    try:
        with path.open("rb") as stream:
            values = tomllib.load(stream)
    except (OSError, ValueError):
        raise ConfigError("Cannot read valid TOML configuration") from None
    allowed = {item.name for item in fields(Config)}
    if multi:
        allowed = (allowed - {"owner_id"}) | {"owner_ids"}
    if values.keys() - allowed:
        raise ConfigError("Unknown configuration key")
    owner_key = "owner_ids" if multi else "owner_id"
    if not {"token_file", owner_key, "data_dir"} <= values.keys():
        raise ConfigError("Required configuration key is missing")
    for name in ("token_file", "data_dir"):
        value = values[name]
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ConfigError("Configuration paths must be nonempty strings")
        candidate = Path(value)
        values[name] = candidate if candidate.is_absolute() else path.absolute().parent / candidate
    return values


def load_config(path: Path) -> Config:
    values = _load_values(path)
    try:
        return Config(**values)
    except (TypeError, ValueError):
        raise ConfigError("Invalid configuration value") from None


def read_token(config: Config) -> str:
    """Read a bounded regular token file without following its final symlink."""
    try:
        descriptor = os.open(config.token_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ConfigError("Token file must be a regular file")
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ConfigError("Token file exceeds the size limit")
        token = raw.decode("ascii").strip()
    except (OSError, UnicodeError):
        raise ConfigError("Cannot read token file") from None
    if not re.fullmatch(r"[1-9][0-9]{0,19}:[A-Za-z0-9_-]{20,256}", token):
        raise ConfigError("Token file does not contain a valid bot token")
    return token


def load_multi_config(path: Path) -> tuple[Path, list[Config]]:
    values = _load_values(path, multi=True)
    owners = values.pop("owner_ids")
    if (
        not isinstance(owners, list)
        or not 1 <= len(owners) <= 10
        or any(type(owner) is not int or not 0 < owner <= 2**63 - 1 for owner in owners)
        or len(set(owners)) != len(owners)
    ):
        raise ConfigError("owner_ids must contain one to ten distinct positive user IDs")
    root = values.pop("data_dir")
    try:
        configs = [
            Config(**values, owner_id=owner, data_dir=root / "accounts" / str(owner))
            for owner in owners
        ]
    except (TypeError, ValueError):
        raise ConfigError("Invalid configuration value") from None
    return root, configs
