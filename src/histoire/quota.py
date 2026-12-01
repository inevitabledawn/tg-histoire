# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Count archive files plus the unfilled part of durable media reservations."""

import os
import shutil
import stat
from collections.abc import Sequence
from dataclasses import dataclass

from histoire.config import Config
from histoire.filesystem import FilesystemError, safe_media_path

METADATA_HEADROOM = 64 * 1024
type Reservations = Sequence[tuple[str | None, int]]


@dataclass(frozen=True, slots=True)
class Usage:
    physical_bytes: int
    reserved_bytes: int
    free_bytes: int

    @property
    def total_bytes(self) -> int:
        return self.physical_bytes + self.reserved_bytes


def usage(config: Config, reservations: Reservations = ()) -> Usage:
    def fail(error: OSError) -> None:
        raise error

    physical = 0
    for root, directories, names in os.walk(config.data_dir, followlinks=False, onerror=fail):
        for name in (*directories, *names):
            entry = os.path.join(root, name)
            info = os.lstat(entry)
            if stat.S_ISLNK(info.st_mode):
                raise FilesystemError("unsafe_archive_entry")
            if stat.S_ISREG(info.st_mode):
                physical += info.st_size
            elif not stat.S_ISDIR(info.st_mode):
                raise FilesystemError("unsafe_archive_entry")
    remaining = 0
    for relative, reserved in reservations:
        written = 0
        if relative is not None:
            for candidate in (relative, relative + ".0"):
                path = safe_media_path(config.data_dir, candidate)
                try:
                    written += path.stat().st_size
                except FileNotFoundError:
                    pass
        remaining += max(0, reserved - written)
    return Usage(physical, remaining, shutil.disk_usage(config.data_dir).free)


def pressure(
    config: Config,
    reservations: Reservations = (),
    *,
    extra_bytes: int = 0,
    metadata_headroom: int = METADATA_HEADROOM,
) -> str | None:
    try:
        current = usage(config, reservations)
    except (OSError, FilesystemError):
        return "filesystem_unavailable"
    if current.total_bytes + extra_bytes + metadata_headroom > config.total_budget_bytes:
        return "archive_budget"
    if current.free_bytes - current.reserved_bytes - extra_bytes - metadata_headroom < (
        config.free_space_reserve_bytes
    ):
        return "free_space"
    return None
