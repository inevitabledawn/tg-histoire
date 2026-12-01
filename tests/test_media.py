# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import errno
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from unittest.mock import patch

from aiogram.types import File

from histoire.access import ConnectionCache, ConnectionInfo
from histoire.config import Config
from histoire.events import MediaAttachment, MessageEvent
from histoire.media import MediaWorker
from histoire.storage import Storage
from histoire.telegram import TransientTelegramError

NOW = 1_800_000_000


class FakeMediaTransport:
    def __init__(self) -> None:
        self.chunks = [b"test"]
        self.remote_size: int | None = None
        self.requests = 0
        self.after_chunks: Callable[[], Awaitable[None]] | None = None
        self.error: Exception | None = None

    async def get_business_connection(self, connection_id: str) -> ConnectionInfo:
        return ConnectionInfo(connection_id, 1, True, NOW)

    async def get_file(self, file_id: str) -> File:
        self.requests += 1
        if self.error is not None:
            raise self.error
        return File(
            file_id=file_id,
            file_unique_id="unique",
            file_size=self.remote_size,
            file_path="documents/file.bin",
        )

    async def stream_file(self, path: str) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk
        if self.after_chunks is not None:
            await self.after_chunks()


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.config = Config(
            self.directory / "token",
            1,
            self.directory,
            max_file_bytes=8,
            total_budget_bytes=4 * 1024**2,
            free_space_reserve_bytes=1,
        )
        self.store = await Storage(
            self.directory / "archive.db", 1, 2, default_media_enabled=True, max_file_bytes=8
        ).open()
        await self.store.call(self.store.verify_connection, "connection", 1, True, NOW)

        def select(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO chats(connection_id,chat_id,observed_at) VALUES('connection',10,?)",
                (NOW,),
            )
            self.store.select_chat("connection", 10, NOW)

        await self.store.call(self.store.transaction, select)
        self.transport = FakeMediaTransport()
        self.worker = MediaWorker(
            self.store,
            self.transport,
            ConnectionCache(self.transport, 1),
            asyncio.Lock(),
            self.config,
        )

    async def asyncTearDown(self) -> None:
        await self.store.close()
        self.temp.cleanup()

    async def sql(self, query: str) -> list[dict[str, object]]:
        return await self.store.call(lambda: [dict(row) for row in self.store.db.execute(query)])

    async def enqueue(self, expected: int | None = None, count: int = 1) -> None:
        event = MessageEvent(
            1,
            "connection",
            10,
            1,
            NOW,
            NOW,
            text="PRIVATE_TEXT",
            media=tuple(
                MediaAttachment(
                    "document",
                    "PRIVATE_FILE_ID",
                    expected_size=expected,
                    original_name="../../untrusted",
                )
                for _ in range(count)
            ),
        )
        await self.store.call(self.store.apply, event, NOW)

    async def test_unlimited_retention_keeps_old_media_job_valid(self) -> None:
        await self.enqueue()
        later = NOW + 31 * 86400
        self.assertFalse(await self.store.call(self.worker._valid, 1, later))
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=0)
        )
        self.assertTrue(await self.store.call(self.worker._valid, 1, later))

    async def test_revocation_after_cache_expiry_removes_download(self) -> None:
        await self.enqueue()
        await self.worker.recover()
        await self.worker.connections.authorize("connection", NOW - 59)
        clock = [100.0]

        async def revoked(connection_id: str) -> ConnectionInfo:
            return ConnectionInfo(connection_id, 1, False, NOW + 2)

        async def expire() -> None:
            clock[0] += 2

        self.transport.after_chunks = expire
        self.transport.get_business_connection = revoked
        with patch("histoire.media.time.monotonic", side_effect=lambda: clock[0]):
            await self.worker.run_once(NOW)
        row = (await self.sql("SELECT state,reservation_bytes FROM media"))[0]
        self.assertEqual(row, {"state": "cancelled", "reservation_bytes": 0})
        self.assertEqual(list((self.directory / "media").iterdir()), [])

    async def test_expired_authorization_on_storage_thread_prevents_ready_commit(self) -> None:
        await self.enqueue()
        await self.worker.recover()
        await self.worker.connections.authorize("connection", NOW - 59)
        await self.store.call(
            lambda: self.store.db.execute("UPDATE connections SET checked_at=?", (NOW - 59,))
        )
        clock = [100.0]
        finish = self.worker._finish

        def delayed_finish(*args, **kwargs):
            clock[0] += 2
            return finish(*args, **kwargs)

        with (
            patch("histoire.media.time.monotonic", side_effect=lambda: clock[0]),
            patch.object(self.worker, "_finish", delayed_finish),
        ):
            await self.worker.run_once(NOW)
        self.assertNotEqual((await self.sql("SELECT state FROM media"))[0]["state"], "ready")
        self.assertEqual(list((self.directory / "media").iterdir()), [])

    async def test_expired_cache_refresh_allows_still_authorized_download(self) -> None:
        await self.enqueue()
        await self.worker.recover()
        await self.worker.connections.authorize("connection", NOW - 59)
        clock = [100.0]

        async def expire() -> None:
            clock[0] += 2

        self.transport.after_chunks = expire
        with patch("histoire.media.time.monotonic", side_effect=lambda: clock[0]):
            await self.worker.run_once(NOW)
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "ready")
        self.assertEqual(
            (await self.sql("SELECT checked_at FROM connections"))[0]["checked_at"], NOW + 2
        )

    async def test_unknown_size_reserved_bounded_and_finalized(self) -> None:
        await self.enqueue()
        observed: list[int] = []

        async def inspect_reservation() -> None:
            rows = await self.sql("SELECT reservation_bytes FROM media")
            observed.append(int(rows[0]["reservation_bytes"]))

        self.transport.after_chunks = inspect_reservation
        self.assertTrue(await self.worker.run_once(NOW))
        row = (await self.sql("SELECT * FROM media"))[0]
        self.assertEqual(observed, [8])
        self.assertEqual(row["state"], "ready")
        self.assertEqual(row["actual_size"], 4)
        self.assertEqual(row["reservation_bytes"], 0)
        path = self.directory / str(row["relative_path"])
        self.assertEqual(path.read_bytes(), b"test")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(path.with_name(path.name + ".0").exists())
        self.assertIsNone(await self.worker.pressure())

    async def test_actual_oversize_does_not_discard_text(self) -> None:
        await self.enqueue()
        self.transport.chunks = [b"1234", b"56789"]
        await self.worker.run_once(NOW)
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "oversize")
        self.assertEqual((await self.sql("SELECT text FROM revisions"))[0]["text"], "PRIVATE_TEXT")
        self.assertEqual(list((self.directory / "media").iterdir()), [])

    async def test_declared_oversize_and_queue_limit_are_explicit(self) -> None:
        self.store.max_media_jobs = 1
        await self.enqueue(count=2)
        self.assertEqual(
            [r["state"] for r in await self.sql("SELECT state FROM media ORDER BY id")],
            ["pending", "queue_full"],
        )
        await self.worker.run_once(NOW)
        self.assertEqual(self.transport.requests, 1)

    async def test_underreported_size_still_enforces_actual_cap(self) -> None:
        await self.enqueue(expected=1)
        self.transport.chunks = [b"123456789"]
        await self.worker.run_once(NOW)
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "oversize")

    async def test_quota_pressure_skips_media_before_external_download(self) -> None:
        await self.enqueue()
        with patch("histoire.media.pressure", return_value="archive_budget"):
            await self.worker.run_once(NOW)
        row = (await self.sql("SELECT * FROM media"))[0]
        self.assertEqual((row["state"], row["error_code"]), ("skipped", "archive_budget"))
        self.assertEqual(self.transport.requests, 0)

    async def test_disk_full_is_sanitized_and_cleans_partial_file(self) -> None:
        await self.enqueue()
        await self.worker.recover()
        with patch("histoire.media.os.fsync", side_effect=OSError(errno.ENOSPC, "PRIVATE_SECRET")):
            await self.worker.run_once(NOW)
        row = (await self.sql("SELECT * FROM media"))[0]
        self.assertEqual((row["state"], row["error_code"]), ("failed", "filesystem_failed"))
        self.assertEqual(list((self.directory / "media").iterdir()), [])
        self.assertNotIn("PRIVATE_SECRET", str(row))

    async def test_generation_change_cancels_before_rename(self) -> None:
        await self.enqueue()

        async def revoke() -> None:
            await self.store.call(
                self.store.transaction,
                lambda db: db.execute("UPDATE chats SET generation=generation+1"),
            )

        self.transport.after_chunks = revoke
        await self.worker.run_once(NOW)
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "cancelled")
        self.assertEqual(list((self.directory / "media").iterdir()), [])

    async def test_retention_expiring_during_download_cancels_before_finalization(self) -> None:
        await self.store.call(
            self.store.transaction,
            lambda db: (
                self.store.update_settings(retention_days=1),
                db.execute("UPDATE chats SET capture_start=?", (NOW - 86400,)),
            ),
        )
        event = MessageEvent(
            1,
            "connection",
            10,
            1,
            NOW - 86400 + 1,
            NOW,
            media=(MediaAttachment("document", "file"),),
        )
        await self.store.call(self.store.apply, event, NOW)
        clock = [100.0]

        async def expire() -> None:
            clock[0] += 2

        self.transport.after_chunks = expire
        with patch("histoire.media.time.monotonic", side_effect=lambda: clock[0]):
            await self.worker.run_once(NOW)
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "cancelled")
        self.assertEqual(list((self.directory / "media").iterdir()), [])

    async def test_symlink_is_not_followed_and_failed_cleanup_remains_visible(self) -> None:
        await self.enqueue()
        await self.worker.recover()
        outside = self.directory / "victim"
        outside.write_bytes(b"KEEP")
        relative = "media/" + "a" * 32
        download = self.worker._download

        async def attacked_download(*args):
            (self.directory / (relative + ".0")).symlink_to(outside)
            return await download(*args)

        with (
            patch("histoire.media.secrets.token_hex", return_value="a" * 32),
            patch.object(self.worker, "_download", attacked_download),
        ):
            await self.worker.run_once(NOW)
        self.assertEqual(outside.read_bytes(), b"KEEP")
        rows = await self.sql("SELECT * FROM file_cleanup WHERE state!='done'")
        self.assertTrue(rows)
        self.assertEqual(rows[0]["error_code"], "unlink_failed")

    async def test_interrupted_download_and_rename_are_cleaned_and_requeued(self) -> None:
        await self.enqueue()
        (self.directory / "media").mkdir()
        relative = "media/" + "b" * 32
        for name in (relative, relative + ".0"):
            (self.directory / name).write_bytes(b"partial")
        await self.store.call(
            self.store.transaction,
            lambda db: db.execute(
                "UPDATE media SET state='downloading',relative_path=?,reservation_bytes=8",
                (relative,),
            ),
        )
        await self.worker.recover()
        self.assertEqual(list((self.directory / "media").iterdir()), [])
        row = (await self.sql("SELECT * FROM media"))[0]
        self.assertEqual(
            (row["state"], row["reservation_bytes"], row["relative_path"]), ("pending", 0, None)
        )
        await self.worker.run_once(NOW)
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "ready")

    async def test_unlink_failure_is_durable_then_retried(self) -> None:
        await self.enqueue()
        self.transport.chunks = [b"1234", b"56789"]
        await self.worker.recover()
        unlink = Path.unlink

        def fail_temp(path: Path, *args: object, **kwargs: object) -> None:
            if path.name.endswith(".0") and path.exists():
                raise PermissionError("PRIVATE_SECRET")
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_temp):
            await self.worker.run_once(NOW)
        self.assertTrue(await self.sql("SELECT * FROM file_cleanup WHERE state!='done'"))
        self.assertTrue(list((self.directory / "media").iterdir()))
        await self.worker._cleanup(NOW + 60)
        self.assertEqual(list((self.directory / "media").iterdir()), [])

    async def test_transient_file_error_retries_without_text_loss(self) -> None:
        await self.enqueue()
        self.transport.error = TransientTelegramError(20)
        await self.worker.run_once(NOW)
        row = (await self.sql("SELECT * FROM media"))[0]
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["next_attempt_at"], NOW + 20)
        self.assertEqual(row["reservation_bytes"], 0)
        self.assertEqual(len(await self.sql("SELECT * FROM revisions")), 1)

    async def test_process_crash_after_rename_recovers_tracked_file(self) -> None:
        directory = self.directory / "crash"
        script = textwrap.dedent("""
            import asyncio, os, sys
            from pathlib import Path
            from aiogram.types import File
            from histoire.access import ConnectionCache, ConnectionInfo
            from histoire.config import Config
            from histoire.events import MediaAttachment, MessageEvent
            from histoire.media import MediaWorker
            from histoire.storage import Storage
            import histoire.media as media
            NOW = 1800000000
            class Source:
                async def get_business_connection(self, name):
                    return ConnectionInfo(name, 1, True, NOW)
                async def get_file(self, name):
                    return File(file_id=name,file_unique_id="u",file_path="documents/file.bin")
                async def stream_file(self, path):
                    yield b"test"
            async def main():
                directory=Path(sys.argv[1])
                config=Config(directory/"token",1,directory,max_file_bytes=8,
                              total_budget_bytes=4*1024**2,free_space_reserve_bytes=1)
                store=await Storage(directory/"archive.db",1,2,
                                    default_media_enabled=True,max_file_bytes=8).open()
                await store.call(store.verify_connection,"connection",1,True,NOW)
                def select(db):
                    db.execute("INSERT INTO chats(connection_id,chat_id,observed_at) "
                               "VALUES('connection',10,?)",(NOW,))
                    store.select_chat("connection",10,NOW)
                await store.call(store.transaction,select)
                event=MessageEvent(1,"connection",10,1,NOW,NOW,
                                   media=(MediaAttachment("document","file"),))
                await store.call(store.apply,event,NOW)
                rename=media.os.replace
                def crash(source,target):
                    rename(source,target)
                    os._exit(73)
                media.os.replace=crash
                source=Source()
                worker=MediaWorker(store,source,ConnectionCache(source,1),asyncio.Lock(),config)
                await worker.run_once(NOW)
            asyncio.run(main())
        """)
        result = subprocess.run(
            [sys.executable, "-c", script, str(directory)], capture_output=True, timeout=20
        )
        self.assertEqual(result.returncode, 73, result.stderr.decode())
        self.assertTrue(list((directory / "media").iterdir()))
        config = Config(
            directory / "token",
            1,
            directory,
            max_file_bytes=8,
            total_budget_bytes=4 * 1024**2,
            free_space_reserve_bytes=1,
        )
        async with Storage(directory / "archive.db", 1, 2, max_file_bytes=8) as store:
            worker = MediaWorker(
                store, self.transport, ConnectionCache(self.transport, 1), asyncio.Lock(), config
            )
            await worker.recover()
            self.assertEqual(list((directory / "media").iterdir()), [])
            await worker.run_once(NOW)
            row = await store.call(lambda: dict(store.db.execute("SELECT * FROM media").fetchone()))
            self.assertEqual(row["state"], "ready")
