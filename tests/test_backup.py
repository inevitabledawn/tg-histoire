# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import hashlib
import json
import shutil
import sqlite3
import subprocess
import tarfile
from pathlib import Path

import pytest

from histoire.backup import BackupError, create_backup, restore_backup
from histoire.config import Config
from histoire.events import MediaAttachment, MessageEvent
from histoire.storage import Storage


@pytest.mark.parametrize("mutation", ["trigger", "view", "constraint"])
def test_restore_rejects_modified_schema_before_policy_updates(
    tmp_path: Path, mutation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from histoire import backup

    async def setup() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2):
            pass

    asyncio.run(setup())
    with sqlite3.connect(tmp_path / "archive.db") as db:
        db.row_factory = sqlite3.Row
        identity = dict(db.execute("SELECT * FROM installation").fetchone())
        if mutation == "trigger":
            db.executescript(
                "CREATE TRIGGER unpause AFTER UPDATE OF paused ON capture_policy "
                "BEGIN UPDATE capture_policy SET paused=0 WHERE singleton=1; END;"
            )
        elif mutation == "view":
            db.executescript(
                "DROP TABLE installation; CREATE VIEW installation AS "
                "SELECT 1 AS singleton,1 AS owner_id,2 AS bot_id,5 AS schema_version;"
            )
        else:
            db.executescript(
                "DROP TABLE capture_policy; CREATE TABLE capture_policy "
                "(singleton INTEGER PRIMARY KEY, capture_since INTEGER, paused INTEGER);"
                "INSERT INTO capture_policy VALUES(1,100,0);"
            )
    db.close()
    data = (tmp_path / "archive.db").read_bytes()
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "format": 1,
                "identity": identity,
                "files": {
                    "archive.db": {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                },
            }
        )
    )
    bundle = tmp_path / "hostile.tar"
    with tarfile.open(bundle, "w") as tar:
        for name in ("archive.db", "manifest.json"):
            tar.add(tmp_path / name, arcname=name)

    def decrypt(archive: Path, identity: Path, output: Path, limit: int, executable: str) -> None:
        shutil.copyfile(archive, output)

    monkeypatch.setattr(backup, "_decrypt", decrypt)
    with pytest.raises(BackupError, match="schema"):
        restore_backup(bundle, tmp_path / "restored", tmp_path / "unused-key")
    assert not (tmp_path / "restored").exists()
    assert not list(tmp_path.glob(".histoire-restore-*"))


def test_restore_validation_has_a_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from histoire import backup

    async def setup() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(
                lambda: store.db.executemany(
                    "INSERT INTO receipts VALUES(2,?,'ignored','test',100,'ignored',NULL)",
                    [(index,) for index in range(1000)],
                )
            )

    asyncio.run(setup())
    clock = iter((100.0,))
    monkeypatch.setattr(backup.time, "monotonic", lambda: next(clock, 221.0))
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        backup._prepare_restore(
            tmp_path,
            {
                "identity": {"singleton": 1, "owner_id": 1, "bot_id": 2, "schema_version": 7},
                "files": {"archive.db": {}},
            },
        )


def test_encrypted_round_trip(tmp_path: Path) -> None:
    age = shutil.which("age")
    keygen = shutil.which("age-keygen")
    if not age or not keygen:
        pytest.skip("Operator age tools are not installed")
    source = tmp_path / "source"
    config = Config(tmp_path / "token", 1, source)

    async def setup() -> None:
        async with Storage(source / "archive.db", 1, 2, default_media_enabled=True) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(store.apply, MessageEvent(1, "c", 3, 1, 100, 100), 100)
            await store.call(store.transaction, lambda db: store.select_chat("c", 3, 100))
            await store.call(
                store.apply,
                MessageEvent(
                    2,
                    "c",
                    3,
                    2,
                    101,
                    101,
                    text="secret",
                    media=(MediaAttachment("document", "fake", expected_size=4),),
                ),
                101,
            )

    asyncio.run(setup())
    (source / "media").mkdir(mode=0o700)
    (source / "media" / "abc").write_bytes(b"data")
    with sqlite3.connect(source / "archive.db") as db:
        db.execute("UPDATE media SET state='ready',relative_path='media/abc',actual_size=4")
    key = tmp_path / "key"
    subprocess.run([keygen, "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.run(
        [keygen, "-y", str(key)], check=True, capture_output=True, text=True
    ).stdout.strip()
    backup = tmp_path / "backup.age"
    create_backup(config, backup, recipient, age=age)
    assert b"secret" not in backup.read_bytes()
    restored = tmp_path / "restored"
    restore_backup(backup, restored, key, age=age)
    with sqlite3.connect(restored / "archive.db") as db:
        assert db.execute("SELECT text FROM revisions").fetchone()[0] == "secret"
        assert db.execute("SELECT paused FROM chats").fetchone()[0] == 1
        assert (
            db.execute("SELECT COUNT(*) FROM notifications WHERE state!='cancelled'").fetchone()[0]
            == 0
        )
    assert (restored / "media" / "abc").read_bytes() == b"data"
    assert not list(tmp_path.glob(".histoire-*"))
    with pytest.raises(BackupError, match="new_directory"):
        restore_backup(backup, restored, key, age=age)


def test_failed_age_removes_plaintext(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="age_operation_failed"):
        restore_backup(tmp_path / "missing", tmp_path / "new", tmp_path / "key", age="/nonexistent")
    assert not list(tmp_path.glob(".histoire-*"))
    assert not (tmp_path / "new").exists()


def test_decrypt_is_bounded_while_streaming(tmp_path: Path) -> None:
    from histoire.backup import _decrypt

    writer = tmp_path / "fake-age"
    writer.write_text("#!/bin/sh\nexec yes plaintext\n")
    writer.chmod(0o700)
    output = tmp_path / "partial"
    with pytest.raises(BackupError, match="exceeds_restore_budget"):
        _decrypt(tmp_path / "input", tmp_path / "key", output, 4096, str(writer))
    assert output.stat().st_size <= 4096


def test_backup_rejects_unrestorable_file_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from histoire import backup

    source = tmp_path / "source"

    async def setup() -> None:
        async with Storage(source / "archive.db", 1, 2):
            pass

    asyncio.run(setup())
    monkeypatch.setattr(backup, "MAX_BACKUP_FILES", 1)
    output = tmp_path / "archive.age"
    with pytest.raises(BackupError, match="too_many_files"):
        create_backup(Config(tmp_path / "token", 1, source), output, "age1synthetic")
    assert not output.exists()


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6, 7, 8, 9])
def test_restore_supports_legacy_and_current_schema(tmp_path: Path, version: int) -> None:
    from histoire.__main__ import local_status
    from histoire.backup import _prepare_restore

    directory = tmp_path / "restored"
    directory.mkdir()
    migrations = Path(__file__).parents[1] / "src/histoire/migrations"
    with sqlite3.connect(directory / "archive.db") as db:
        db.executescript((migrations / "001_initial.sql").read_text())
        for target in range(2, version + 1):
            db.executescript(next(migrations.glob(f"{target:03d}_*.sql")).read_text())
        db.execute(f"PRAGMA user_version={version}")
        if version >= 4:
            db.execute("INSERT INTO capture_policy VALUES(1,100,0)")
        db.execute(
            "INSERT INTO installation(singleton,owner_id,bot_id,schema_version) "
            "VALUES(1,1,2,?)",
            (version,),
        )
        db.execute(
            "INSERT INTO settings(singleton,retention_days,notification_mode,media_enabled,"
            "notification_chat_id,missed_notifications) VALUES(1,30,'full_text',1,1,0)"
        )
        db.execute("INSERT INTO connections VALUES('c',1,1,100)")
        db.execute(
            "INSERT INTO chats(connection_id,chat_id,selected,paused,observed_at,capture_start,"
            "generation) VALUES('c',10,1,0,100,100,1)"
        )
        db.execute(
            "INSERT INTO messages(connection_id,chat_id,message_id,created_at,first_seen_at,"
            "deleted_at,original_missing,current_revision_id,current_source_at,current_order) "
            "VALUES('c',10,7,100,100,NULL,0,11,100,11)"
        )
        db.execute("INSERT INTO revisions VALUES(11,'c',10,7,12,100,'edit','text',NULL,NULL)")
        db.execute(
            "INSERT INTO notifications(id,connection_id,chat_id,message_id,revision_id,kind,"
            "update_id,generation,mode_ceiling,next_attempt_at,created_at) "
            "VALUES(21,'c',10,7,11,'edit',12,1,'full_text',100,100)"
        )
        if version >= 2:
            db.execute("UPDATE notifications SET next_part=3")
            db.execute(
                "INSERT INTO media(revision_id,attachment_index,connection_id,chat_id,"
                "message_id,generation,kind,file_id,expected_size,state,next_attempt_at) "
                "VALUES(11,0,'c',10,7,1,?, 'synthetic-file',4,'pending',100)",
                ("sticker" if version >= 7 else "document",),
            )
        db.row_factory = sqlite3.Row
        identity = dict(db.execute("SELECT * FROM installation").fetchone())
    _prepare_restore(directory, {"identity": identity, "files": {"archive.db": {}}})
    with sqlite3.connect(directory / "archive.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert db.execute("SELECT paused,generation FROM chats").fetchone() == (1, 2)
        assert db.execute("SELECT state FROM notifications").fetchone()[0] == "cancelled"
        if version >= 2:
            assert db.execute("SELECT next_part FROM notifications").fetchone()[0] == 3
            assert db.execute("SELECT kind,state FROM media").fetchone() == (
                "sticker" if version >= 7 else "document",
                "cancelled",
            )
    status, _ = local_status(Config(tmp_path / "token", 1, directory))
    assert status["schema_version"] == version

    (directory / "RESTORED.txt").write_text("restored snapshot")

    async def start_restored() -> None:
        async with Storage(directory / "archive.db", 1, 2) as store:
            assert (
                await store.call(lambda: store.db.execute("PRAGMA user_version").fetchone()[0]) == 9
            )
            row = await store.call(
                lambda: store.db.execute("SELECT state,next_part FROM notifications").fetchone()
            )
            assert tuple(row) == ("cancelled", 0 if version == 1 else 3)
            policy = await store.call(
                lambda: store.db.execute(
                    "SELECT capture_since,paused FROM capture_policy"
                ).fetchone()
            )
            assert policy["paused"] == 1
            result = await store.call(
                store.apply,
                MessageEvent(
                    999,
                    "c",
                    30,
                    50,
                    policy["capture_since"] + 1,
                    policy["capture_since"] + 1,
                    text="new unknown chat",
                ),
                policy["capture_since"] + 2,
            )
            assert result.outcome == "ignored"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
                )
                == 1
            )

    asyncio.run(start_restored())


@pytest.mark.parametrize("version", [0, 10])
def test_backup_restore_rejects_unknown_schema(tmp_path: Path, version: int) -> None:
    from histoire.backup import _prepare_restore

    with sqlite3.connect(tmp_path / "archive.db") as db:
        db.execute(f"PRAGMA user_version={version}")
    with pytest.raises(BackupError, match="unsupported_schema_version"):
        _prepare_restore(tmp_path, {"identity": {}, "files": {"archive.db": {}}})


def test_backup_restore_rejects_inconsistent_schema_identity(tmp_path: Path) -> None:
    from histoire.backup import _prepare_restore

    migration = Path(__file__).parents[1] / "src/histoire/migrations/001_initial.sql"
    with sqlite3.connect(tmp_path / "archive.db") as db:
        db.executescript(migration.read_text())
        db.execute("PRAGMA user_version=2")
        db.execute("INSERT INTO installation VALUES(1,1,2,1)")
    with pytest.raises(BackupError, match="installation_schema_mismatch"):
        _prepare_restore(tmp_path, {"identity": {}, "files": {"archive.db": {}}})


@pytest.mark.parametrize(
    "kind", ["traversal", "symlink", "hardlink", "fifo", "duplicate", "oversize", "hash"]
)
def test_restore_rejects_hostile_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import hashlib
    import io
    import json
    import tarfile

    from histoire import backup
    from histoire.filesystem import FilesystemError

    bundle = tmp_path / "crafted.tar"
    data = b"synthetic database"
    manifest = json.dumps(
        {
            "format": 1,
            "identity": {},
            "files": {
                "archive.db": {"size": len(data), "sha256": hashlib.sha256(b"wrong").hexdigest()}
            },
        }
    ).encode()
    with tarfile.open(bundle, "w") as tar:
        header = tarfile.TarInfo("manifest.json")
        header.size = len(manifest)
        tar.addfile(header, io.BytesIO(manifest))
        member = tarfile.TarInfo("archive.db")
        member.size = len(data)
        if kind == "traversal":
            member.name = "../outside"
        elif kind in ("symlink", "hardlink", "fifo"):
            member.type = {
                "symlink": tarfile.SYMTYPE,
                "hardlink": tarfile.LNKTYPE,
                "fifo": tarfile.FIFOTYPE,
            }[kind]
            member.linkname = "../outside"
            member.size = 0
        tar.addfile(member, io.BytesIO(data))
        if kind == "duplicate":
            tar.addfile(member, io.BytesIO(data))

    def decrypt(archive: Path, identity: Path, output: Path, limit: int, executable: str) -> None:
        shutil.copyfile(bundle, output)

    monkeypatch.setattr(backup, "_decrypt", decrypt)
    destination = tmp_path / "restored"
    with pytest.raises((BackupError, FilesystemError)):
        restore_backup(
            bundle, destination, tmp_path / "key", max_bytes=10 if kind == "oversize" else 1024**2
        )
    assert not destination.exists()
    assert not (tmp_path / "outside").exists()
    assert not list(tmp_path.glob(".histoire-restore-*"))


@pytest.mark.parametrize("kind", ["too_many", "pax_metadata", "sparse_pax", "large_manifest"])
def test_restore_bounds_tar_headers_and_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import io
    import tarfile

    from histoire import backup

    bundle = tmp_path / "synthetic.tar"
    with tarfile.open(bundle, "w") as tar:
        if kind == "pax_metadata":
            header = tarfile.TarInfo("metadata")
            header.type = tarfile.XHDTYPE
            header.size = backup.MAX_TAR_METADATA_BYTES + 1
            tar.addfile(header, io.BytesIO(b"x" * header.size))
        elif kind == "sparse_pax":
            header = tarfile.TarInfo("archive.db")
            header.pax_headers = {"GNU.sparse.major": "1", "GNU.sparse.minor": "0"}
            header.size = 512
            tar.addfile(header, io.BytesIO(b"1\n0\n512\n".ljust(512, b"\0")))
        else:
            header = tarfile.TarInfo("manifest.json")
            content = b"x" * (backup.MAX_MANIFEST_BYTES + 1) if kind == "large_manifest" else b"{}"
            header.size = len(content)
            tar.addfile(header, io.BytesIO(content))
            if kind == "too_many":
                monkeypatch.setattr(backup, "MAX_BACKUP_FILES", 3)
                for index in range(3):
                    tar.addfile(tarfile.TarInfo(f"media/{index:032x}"))

    def decrypt(archive: Path, identity: Path, output: Path, limit: int, executable: str) -> None:
        shutil.copyfile(bundle, output)

    monkeypatch.setattr(backup, "_decrypt", decrypt)
    destination = tmp_path / "restored"
    with pytest.raises(BackupError, match="too_many_files|invalid_backup_members|restore_budget"):
        restore_backup(bundle, destination, tmp_path / "key", max_bytes=2 * 1024**2)
    assert not destination.exists()
