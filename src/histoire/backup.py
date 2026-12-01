# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Offline encrypted snapshots; age remains an operator-installed executable."""

import hashlib
import json
import os
import selectors
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any, cast

from histoire.config import Config
from histoire.filesystem import installation_lock, safe_media_path
from histoire.storage import SUPPORTED_SCHEMA_VERSIONS


class BackupError(RuntimeError):
    """Sanitized backup or restoration failure."""


MAX_BACKUP_FILES = 10_000
MAX_MANIFEST_BYTES = 1024**2
MAX_TAR_METADATA_BYTES = 64 * 1024


class _BoundedTarInfo(tarfile.TarInfo):
    def _proc_member(self, archive: tarfile.TarFile) -> tarfile.TarInfo:
        if self.type == tarfile.GNUTYPE_SPARSE or (
            self.type
            in (
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
                tarfile.SOLARIS_XHDTYPE,
                tarfile.GNUTYPE_LONGNAME,
                tarfile.GNUTYPE_LONGLINK,
            )
            and self.size > MAX_TAR_METADATA_BYTES
        ):
            raise tarfile.HeaderError("unsupported_tar_metadata")
        return cast(tarfile.TarInfo, super()._proc_member(archive))  # type: ignore[misc]

    def _proc_gnusparse_10(self, *args: Any) -> None:
        raise tarfile.HeaderError("unsupported_sparse_member")


def _age(args: list[str], executable: str) -> None:
    try:
        subprocess.run([executable, *args], check=True, capture_output=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        raise BackupError("age_operation_failed") from None


def _decrypt(archive: Path, identity: Path, output: Path, limit: int, executable: str) -> None:
    """Bound plaintext while age authenticates the stream; never expose partial output."""
    if limit <= 0:
        raise BackupError("invalid_restore_budget")
    try:
        process = subprocess.Popen(
            [executable, "--decrypt", "--identity", str(identity), str(archive)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise BackupError("age_operation_failed") from None
    try:
        assert process.stdout is not None
        total = 0
        deadline = time.monotonic() + 600
        with selectors.DefaultSelector() as selector, output.open("xb") as target:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise BackupError("age_operation_failed")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise BackupError("backup_exceeds_restore_budget")
                target.write(chunk)
        if process.wait(timeout=max(1, deadline - time.monotonic())) != 0:
            raise BackupError("age_operation_failed")
    except (OSError, subprocess.SubprocessError):
        raise BackupError("age_operation_failed") from None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _connect(path: Path) -> sqlite3.Connection:
    if path.is_symlink() or not path.is_file():
        raise BackupError("unsafe_or_missing_database")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _validate_schema(db: sqlite3.Connection) -> dict[str, Any]:
    db.execute("PRAGMA trusted_schema=OFF")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise BackupError("unsupported_schema_version")
    # Compare executable schema before querying any table supplied by the backup.
    schema_query = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
    with closing(sqlite3.connect(":memory:")) as reference:
        migrations = Path(__file__).parent / "migrations"
        for target in range(1, version + 1):
            reference.executescript(next(migrations.glob(f"{target:03d}_*.sql")).read_text())
        expected = reference.execute(schema_query).fetchall()
    if [tuple(row) for row in db.execute(schema_query)] != expected:
        raise BackupError("installation_schema_mismatch")
    identity = db.execute("SELECT * FROM installation").fetchone()
    if identity is None or identity["schema_version"] != version:
        raise BackupError("installation_schema_mismatch")
    return dict(identity)


def create_backup(config: Config, output: Path, recipient: str, *, age: str = "age") -> None:
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise BackupError("backup_destination_exists")
    with (
        installation_lock(config.data_dir),
        tempfile.TemporaryDirectory(prefix=".histoire-backup-", dir=output.parent) as temporary,
    ):
        stage = Path(temporary)
        snapshot = stage / "archive.db"
        source = _connect((config.data_dir / "archive.db").absolute())
        try:
            _validate_schema(source)
            if source.execute("SELECT 1 FROM purge_operations WHERE phase!='complete'").fetchone():
                raise BackupError("cleanup_incomplete_start_runtime_first")
            if source.execute("SELECT 1 FROM file_cleanup WHERE state!='done'").fetchone():
                raise BackupError("cleanup_incomplete_start_runtime_first")
            with sqlite3.connect(snapshot) as target:
                source.backup(target)
        finally:
            source.close()
        snapshot.chmod(0o600)
        db = _connect(snapshot)
        try:
            identity = _validate_schema(db)
            if identity["owner_id"] != config.owner_id:
                raise BackupError("installation_identity_mismatch")
            paths = [
                row[0] for row in db.execute("SELECT relative_path FROM media WHERE state='ready'")
            ]
            if len(paths) + 2 > MAX_BACKUP_FILES:
                raise BackupError("backup_has_too_many_files")
        finally:
            db.close()
        (stage / "media").mkdir(mode=0o700)
        for relative in paths:
            source_path = safe_media_path(config.data_dir, relative)
            target_path = safe_media_path(stage, relative)
            shutil.copyfile(source_path, target_path, follow_symlinks=False)
            target_path.chmod(0o600)
        files = ["archive.db", *paths]
        manifest = {
            "format": 1,
            "identity": identity,
            "files": {
                name: {"size": (stage / name).stat().st_size, "sha256": _digest(stage / name)}
                for name in files
            },
        }
        manifest_bytes = json.dumps(manifest).encode("utf-8")
        if len(manifest_bytes) > MAX_MANIFEST_BYTES:
            raise BackupError("backup_manifest_too_large")
        (stage / "manifest.json").write_bytes(manifest_bytes)
        bundle = stage / "bundle.tar"
        with tarfile.open(bundle, "w") as tar:
            for name in ["manifest.json", *files]:
                tar.add(stage / name, arcname=name, recursive=False)
        encrypted = stage / "encrypted.age"
        _age(["--encrypt", "--recipient", recipient, "--output", str(encrypted), str(bundle)], age)
        encrypted.chmod(0o600)
        with encrypted.open("rb") as stream:
            os.fsync(stream.fileno())
        # Hard-link creation refuses to overwrite a destination created concurrently.
        os.link(encrypted, output)


def restore_backup(
    archive: Path,
    destination: Path,
    identity_file: Path,
    *,
    age: str = "age",
    max_bytes: int = 1024**3,
) -> None:
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise BackupError("restore_requires_new_directory")
    with tempfile.TemporaryDirectory(
        prefix=".histoire-restore-", dir=destination.parent
    ) as temporary:
        stage = Path(temporary)
        bundle = stage / "bundle.tar"
        _decrypt(archive, identity_file, bundle, max_bytes + 16 * 1024**2, age)
        if bundle.stat().st_size > max_bytes + 16 * 1024**2:
            raise BackupError("backup_exceeds_restore_budget")
        restored = stage / "restored"
        restored.mkdir(mode=0o700)
        (restored / "media").mkdir(mode=0o700)
        names: set[str] = set()
        total = 0
        try:
            with tarfile.open(  # type: ignore[call-overload]
                bundle, "r:", stream=True, tarinfo=_BoundedTarInfo
            ) as tar:
                for member in tar:
                    if member.name in names:
                        raise BackupError("invalid_backup_members")
                    names.add(member.name)
                    if len(names) > MAX_BACKUP_FILES:
                        raise BackupError("backup_has_too_many_files")
                    if not member.isfile() or member.size < 0:
                        raise BackupError("invalid_backup_member")
                    if member.name not in ("archive.db", "manifest.json"):
                        safe_media_path(restored, member.name)
                    total += member.size
                    if total > max_bytes or (
                        member.name == "manifest.json" and member.size > MAX_MANIFEST_BYTES
                    ):
                        raise BackupError("backup_exceeds_restore_budget")
                    stream = tar.extractfile(member)
                    if stream is None:
                        raise BackupError("invalid_backup_member")
                    with stream, (restored / member.name).open("xb") as target:
                        shutil.copyfileobj(stream, target)
                    (restored / member.name).chmod(0o600)
        except tarfile.TarError:
            raise BackupError("invalid_backup_members") from None
        if "manifest.json" not in names:
            raise BackupError("invalid_backup_members")
        try:
            manifest: dict[str, Any] = json.loads((restored / "manifest.json").read_text())
            if manifest["format"] != 1 or set(manifest["files"]) != names - {"manifest.json"}:
                raise BackupError("invalid_manifest")
            for name, expected in manifest["files"].items():
                path = restored / name
                if path.stat().st_size != expected["size"] or _digest(path) != expected["sha256"]:
                    raise BackupError("backup_integrity_failed")
            _prepare_restore(restored, manifest)
        except (KeyError, TypeError, ValueError, sqlite3.Error):
            raise BackupError("invalid_backup") from None
        (restored / "manifest.json").unlink()
        (restored / "RESTORED.txt").write_text(
            "Restored offline snapshot. Old backups can reintroduce purged data. "
            "Review scopes and snapshot age before explicit /chats resume all.\n",
            encoding="utf-8",
        )
        os.rename(restored, destination)


def _prepare_restore(directory: Path, manifest: dict[str, Any]) -> None:
    with closing(sqlite3.connect(directory / "archive.db")) as db:
        db.row_factory = sqlite3.Row
        deadline = time.monotonic() + 120
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        identity = _validate_schema(db)
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("backup_integrity_failed")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise BackupError("backup_integrity_failed")
        if identity != manifest["identity"]:
            raise BackupError("installation_identity_mismatch")
        ready = {
            row[0] for row in db.execute("SELECT relative_path FROM media WHERE state='ready'")
        }
        if ready != set(manifest["files"]) - {"archive.db"}:
            raise BackupError("media_manifest_mismatch")
        if identity["schema_version"] >= 4:
            db.execute("UPDATE capture_policy SET paused=1 WHERE singleton=1")
            policy = db.execute("SELECT paused FROM capture_policy WHERE singleton=1").fetchone()
            if policy is None or policy[0] != 1:
                raise BackupError("invalid_restored_policy")
        db.execute("UPDATE chats SET paused=1,generation=generation+1")
        db.execute("UPDATE notifications SET state='cancelled'")
        db.execute(
            "UPDATE media SET state='cancelled',reservation_bytes=0 "
            "WHERE state IN ('pending','downloading')"
        )
        db.execute("DELETE FROM purge_requests")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
