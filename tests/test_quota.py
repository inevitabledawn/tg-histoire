# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from histoire.config import Config
from histoire.quota import pressure, usage


def settings(path: Path, **changes: int) -> Config:
    return Config(
        path / "token",
        1,
        path,
        max_file_bytes=10,
        free_space_reserve_bytes=100,
        total_budget_bytes=1024**2,
        **changes,
    )


def test_usage_counts_journals_temp_media_and_only_unfilled_reservations(tmp_path: Path) -> None:
    config = settings(tmp_path)
    (tmp_path / "media").mkdir()
    for name, size in (
        ("archive.db", 10),
        ("archive.db-wal", 20),
        ("archive.db-shm", 30),
        ("media/abc", 40),
        ("media/def.0", 50),
    ):
        (tmp_path / name).write_bytes(b"x" * size)
    current = usage(config, [("media/abc", 40), ("media/def", 80), (None, 15)])
    assert current.physical_bytes == 150
    assert current.reserved_bytes == 45
    assert current.total_bytes == 195


def test_quota_and_free_reserve_pressure(tmp_path: Path) -> None:
    config = settings(tmp_path)
    assert pressure(config, [(None, 1024**2)]) == "archive_budget"
    with patch("histoire.quota.shutil.disk_usage", return_value=SimpleNamespace(free=150)):
        assert pressure(config, metadata_headroom=0) is None
        assert pressure(config, [(None, 51)], metadata_headroom=0) == "free_space"
        assert pressure(config, extra_bytes=51, metadata_headroom=0) == "free_space"


def test_quota_refuses_symlink_entries(tmp_path: Path) -> None:
    config = settings(tmp_path)
    (tmp_path / "link").symlink_to(tmp_path.parent)
    assert pressure(config) == "filesystem_unavailable"
