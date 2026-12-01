# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Private local filesystem primitives shared by lifecycle and recovery."""

import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class FilesystemError(RuntimeError):
    """Sanitized filesystem boundary failure."""


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise FilesystemError("unsafe_data_directory")
    path.chmod(0o700)


@contextmanager
def installation_lock(directory: Path) -> Iterator[None]:
    private_directory(directory)
    fd = os.open(directory / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise FilesystemError("unsafe_lock_file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FilesystemError("installation_in_use") from None
        yield
    finally:
        os.close(fd)


def safe_media_path(directory: Path, relative: str) -> Path:
    """Only generated flat names under media are valid persistent paths."""
    parts = Path(relative).parts
    if len(parts) != 2 or parts[0] != "media":
        raise FilesystemError("unsafe_media_path")
    name = parts[1]
    if name in ("", ".", "..") or any(c not in "0123456789abcdef-." for c in name):
        raise FilesystemError("unsafe_media_path")
    root = directory / "media"
    if root.is_symlink():
        raise FilesystemError("unsafe_media_directory")
    path = root / name
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise FilesystemError("unsafe_media_file")
    return path
