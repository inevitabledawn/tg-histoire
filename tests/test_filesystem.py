# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import subprocess
import sys
from pathlib import Path

import pytest

from histoire.filesystem import FilesystemError, installation_lock, safe_media_path


def test_lock_is_exclusive_across_processes(tmp_path: Path) -> None:
    with installation_lock(tmp_path):
        code = (
            "from pathlib import Path; from histoire.filesystem import installation_lock; "
            'installation_lock(Path(__import__("sys").argv[1])).__enter__()'
        )
        result = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True)
        assert result.returncode != 0
        assert b"installation_in_use" in result.stderr
    with installation_lock(tmp_path):
        pass


def test_media_paths_reject_traversal_and_symlinks(tmp_path: Path) -> None:
    for name in ["../secret", "/tmp/file", "media/../secret", "media/token.txt"]:
        with pytest.raises(FilesystemError):
            safe_media_path(tmp_path, name)
    (tmp_path / "media").symlink_to(tmp_path)
    with pytest.raises(FilesystemError):
        safe_media_path(tmp_path, "media/abc")
