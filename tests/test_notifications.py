# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from histoire.access import ConnectionCache, ConnectionInfo
from histoire.events import CapturedMedia, DeletionEvent, MediaAttachment, MessageEvent
from histoire.notifications import NotificationWorker
from histoire.storage import Storage, StorageError
from histoire.telegram import TelegramFailure, TransientTelegramError


class FakeTransport:
    def __init__(self):
        self.owner = 1
        self.enabled = True
        self.sent = []
        self.sent_media = []
        self.media_error = None
        self.error = None
        self.after_send = None
        self.barrier = None
        self.store = None

    async def get_business_connection(self, connection_id):
        return ConnectionInfo(connection_id, self.owner, self.enabled, 100)

    async def send_text(self, chat_id, text):
        assert self.barrier.locked()
        with unittest.TestCase().assertRaises(StorageError):
            _ = self.store.db
        self.sent.append((chat_id, text))
        if self.error:
            raise self.error
        if self.after_send:
            await self.after_send()

    async def send_media(self, chat_id, kind, path):
        assert self.barrier.locked()
        self.sent_media.append((chat_id, kind, path.read_bytes()))
        if self.media_error:
            raise self.media_error


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = await Storage(Path(self.temp.name) / "db", 1, 2).open()
        await self.store.call(self.store.verify_connection, "a", 1, True, 100)
        await self.store.call(
            self.store.transaction,
            lambda db: (
                db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at) VALUES('a',10,100)"
                ),
                self.store.select_chat("a", 10, 100),
                self.store.update_settings(notification_chat_id=1, notification_mode="full_text"),
            ),
        )
        self.transport = FakeTransport()
        self.cache = ConnectionCache(self.transport, 1, 1)
        self.barrier = asyncio.Lock()
        self.transport.barrier = self.barrier
        self.transport.store = self.store
        self.worker = NotificationWorker(self.store, self.transport, self.cache, self.barrier)

    async def asyncTearDown(self):
        await self.store.close()
        self.temp.cleanup()

    async def enqueue(self, text="private text", update=1):
        await self.store.call(
            self.store.apply,
            MessageEvent(update, "a", 10, update, 100, 100, edited=True, text=text),
            101,
        )

    async def sql(self, statement, params=()):
        return await self.store.call(
            lambda: [dict(r) for r in self.store.db.execute(statement, params)]
        )

    async def test_delivers_reference_and_marks_sent_without_network_in_db(self):
        await self.enqueue()
        self.assertTrue(await self.worker.run_once(102))
        self.assertEqual(len(self.transport.sent), 1)
        owner, text = self.transport.sent[0]
        self.assertEqual(owner, 1)
        self.assertIn("private text", text)
        self.assertNotIn("Событие #", text)
        self.assertNotIn("Обнаружено:", text)
        self.assertNotIn("сообщение №", text)
        self.assertEqual((await self.sql("SELECT state FROM notifications"))[0]["state"], "sent")
        self.assertFalse(await self.worker.run_once(102))

    async def test_downgrade_redacts_pending_content_and_opt_in_respects_ceiling(self):
        await self.enqueue()
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(notification_mode="event_only"),
        )
        await self.enqueue("never expose", 2)
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(notification_mode="full_text"),
        )
        await self.worker.run_once(102)
        await self.worker.run_once(102)
        self.assertNotIn("never expose", self.transport.sent[1][1])
        self.assertIn("private text", self.transport.sent[0][1])

    async def test_current_downgrade_applies_before_send(self):
        await self.enqueue()
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(notification_mode="event_only"),
        )
        await self.worker.run_once(102)
        self.assertNotIn("private text", self.transport.sent[0][1])
        self.assertIn("✏️ Сообщение изменено", self.transport.sent[0][1])

    async def test_timeout_retries_same_stable_identifier(self):
        await self.enqueue()
        self.transport.error = TimeoutError("secret URL/token")
        await self.worker.run_once(102)
        row = (await self.sql("SELECT * FROM notifications"))[0]
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["next_attempt_at"], 104)
        self.assertNotIn("secret URL", str(row))
        self.assertFalse(await self.worker.run_once(103))
        self.transport.error = None
        await self.worker.run_once(104)
        self.assertEqual(self.transport.sent[0], self.transport.sent[1])
        self.assertEqual((await self.sql("SELECT attempts FROM notifications"))[0]["attempts"], 2)

    async def test_rate_limit_and_retry_exhaustion(self):
        await self.enqueue()
        self.transport.error = TransientTelegramError(90)
        await self.worker.run_once(102)
        self.assertEqual(
            (await self.sql("SELECT next_attempt_at FROM notifications"))[0]["next_attempt_at"], 192
        )
        await self.store.call(lambda: self.store.db.execute("UPDATE notifications SET attempts=9"))
        await self.worker.run_once(192)
        self.assertEqual(
            (await self.sql("SELECT state,error_code FROM notifications"))[0],
            {"state": "failed", "error_code": "retry_exhausted"},
        )

    async def test_permanent_failure_visible_without_blocking_archive(self):
        await self.enqueue()
        self.transport.error = TelegramFailure("secret transport response")
        await self.worker.run_once(102)
        self.assertEqual(
            (await self.sql("SELECT state,error_code FROM notifications"))[0],
            {"state": "failed", "error_code": "delivery_rejected"},
        )
        await self.enqueue("archive still works", 2)
        self.assertEqual(len(await self.sql("SELECT * FROM revisions")), 2)

    async def test_stale_generation_and_disabled_owner_cancel(self):
        await self.enqueue()
        await self.store.call(
            lambda: self.store.db.execute("UPDATE chats SET generation=generation+1")
        )
        await self.worker.run_once(102)
        self.assertEqual(self.transport.sent, [])
        await self.enqueue(update=2)
        self.transport.owner = 9
        self.cache.invalidate("a")
        await self.worker.run_once(103)
        self.assertEqual(self.transport.sent, [])
        self.assertEqual((await self.sql("SELECT enabled FROM connections"))[0]["enabled"], 0)
        self.assertEqual(
            [r["state"] for r in await self.sql("SELECT state FROM notifications")],
            ["cancelled", "cancelled"],
        )

    async def test_expired_or_removed_revision_is_not_sent(self):
        await self.enqueue()
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=1)
        )
        await self.worker.run_once(100000)
        self.assertEqual(self.transport.sent, [])
        await self.enqueue(update=2)
        await self.store.call(
            lambda: self.store.db.execute("DELETE FROM revisions WHERE update_id=2")
        )
        self.assertFalse(await self.worker.run_once(102))

    async def test_unlimited_retention_delivers_old_content_then_finite_retention_cancels(self):
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=0)
        )
        await self.enqueue("old retained notification")
        await self.worker.run_once(100000000)
        self.assertIn("old retained notification", self.transport.sent[0][1])
        self.assertEqual((await self.sql("SELECT state FROM notifications"))[0]["state"], "sent")
        await self.enqueue("finite expired notification", 2)
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=1)
        )
        await self.worker.run_once(100000001)
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual(
            (await self.sql("SELECT state FROM notifications WHERE id=2"))[0]["state"], "cancelled"
        )

    async def test_multipart_utf16_bound_and_recheck_between_parts(self):
        await self.enqueue("😀" * 4000)
        await self.worker.run_once(102)
        self.assertEqual(len(self.transport.sent), 3)
        for index, (_, text) in enumerate(self.transport.sent, 1):
            self.assertLess(len(text.encode("utf-16-le")) // 2, 4096)
            self.assertIn(f"Часть {index}/3", text)
        await self.enqueue("sensitive" * 1000, 2)

        async def downgrade():
            await self.store.call(
                self.store.transaction,
                lambda db: self.store.update_settings(notification_mode="event_only"),
            )

        self.transport.after_send = downgrade
        await self.worker.run_once(102)
        self.assertEqual(len(self.transport.sent), 4)
        self.assertEqual(
            (await self.sql("SELECT state FROM notifications WHERE id=2"))[0]["state"], "sent"
        )

    async def test_recover_sending_after_ambiguous_crash(self):
        await self.enqueue()
        await self.store.call(
            lambda: self.store.db.execute("UPDATE notifications SET state='sending'")
        )
        await self.worker.run_once(102)
        self.assertEqual(len(self.transport.sent), 1)

    async def test_purge_barrier_serializes_inflight_send(self):
        await self.enqueue()
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def wait_in_send():
            entered.set()
            await finish.wait()

        self.transport.after_send = wait_in_send
        running = asyncio.create_task(self.worker.run_once(102))
        await entered.wait()
        acquired = asyncio.Event()

        async def command():
            async with self.barrier:
                acquired.set()
                await self.store.call(
                    self.store.transaction, lambda db: self.store.pause_chat("a", 10)
                )

        command_task = asyncio.create_task(command())
        await asyncio.sleep(0)
        self.assertFalse(acquired.is_set())
        finish.set()
        await asyncio.gather(running, command_task)
        self.assertTrue(acquired.is_set())
        self.assertEqual(len(self.transport.sent), 1)

    async def test_revocation_during_multipart_stops_later_parts(self):
        await self.enqueue("private" * 1000)

        async def revoke():
            self.transport.enabled = False
            self.cache.invalidate("a")

        self.transport.after_send = revoke
        await self.worker.run_once(102)
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual(
            (await self.sql("SELECT state FROM notifications"))[0]["state"], "cancelled"
        )

    async def test_revocation_during_slow_query_blocks_first_send(self):
        await self.enqueue("synthetic payload")
        original = self.worker._part

        def delayed(*args):
            self.transport.enabled = False
            time.sleep(1.2)
            return original(*args)

        self.worker._part = delayed
        await self.worker.run_once(102)
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(
            (await self.sql("SELECT state FROM notifications"))[0]["state"], "cancelled"
        )

    async def test_retention_expiring_after_assembly_blocks_send(self):
        await self.enqueue("expired synthetic payload")
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=1)
        )
        original = self.worker._part
        clock = [100.0]

        def delayed(*args):
            result = original(*args)
            clock[0] += 2
            return result

        with (
            patch("histoire.notifications.time.monotonic", side_effect=lambda: clock[0]),
            patch.object(self.worker, "_part", delayed),
        ):
            await self.worker.run_once(86500)
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(
            (await self.sql("SELECT state FROM notifications"))[0]["state"], "cancelled"
        )

    async def test_retention_expiring_while_claim_waits_blocks_send(self):
        await self.enqueue("expired while waiting")
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=1)
        )
        original = self.worker._claim
        clock = [100.0]

        def delayed(now):
            clock[0] += 2
            return original(now)

        with (
            patch("histoire.notifications.time.monotonic", side_effect=lambda: clock[0]),
            patch.object(self.worker, "_claim", delayed),
        ):
            await self.worker.run_once(86500)
        self.assertEqual(self.transport.sent, [])

    async def test_edit_shows_correct_before_after_and_deletion_saved_text(self):
        await self.store.call(
            self.store.apply, MessageEvent(1, "a", 10, 50, 100, 100, text="before"), 100
        )
        await self.store.call(
            self.store.apply, MessageEvent(2, "a", 10, 50, 100, 101, edited=True, text="after"), 101
        )
        await self.store.call(self.store.apply, DeletionEvent(3, "a", 10, (50,)), 102)
        await self.worker.run_once(103)
        await self.worker.run_once(103)
        self.assertIn("before → after", self.transport.sent[0][1])
        self.assertIn("🗑 Сообщение удалено", self.transport.sent[1][1])
        self.assertIn("Сохранённое содержимое:\nafter", self.transport.sent[1][1])
        self.assertNotIn("job", self.transport.sent[1][1])

    async def enqueue_deleted_media(self, kind="video_note", ready=True, media_enabled=True):
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(media_enabled=media_enabled),
        )
        await self.store.call(
            self.store.apply,
            MessageEvent(
                1, "a", 10, 50, 100, 100, media=(MediaAttachment(kind, "private-file-id"),)
            ),
            100,
        )
        if ready and media_enabled:
            directory = self.store.path.parent / "media"
            directory.mkdir(exist_ok=True)
            (directory / "abc").write_bytes(b"saved attachment")
            await self.store.call(
                lambda: self.store.db.execute(
                    "UPDATE media SET state='ready',relative_path='media/abc',actual_size=16"
                )
            )
        await self.store.call(self.store.apply, DeletionEvent(2, "a", 10, (50,)), 101)

    async def test_view_once_capture_is_delivered_with_media_in_event_only(self):
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(
                media_enabled=True, notification_mode="event_only"
            ),
        )
        directory = self.store.path.parent / "media"
        directory.mkdir(exist_ok=True)
        (directory / "abc123").write_bytes(b"hidden attachment")
        capture = CapturedMedia(50, 100, (MediaAttachment("photo", "private", "unique"),))
        await self.store.call(
            self.store.apply,
            MessageEvent(1, "a", 10, 51, 100, 101, text=".", capture=capture),
            101,
        )
        await self.store.call(
            lambda: self.store.db.execute(
                "UPDATE media SET state='ready',relative_path='media/abc123',actual_size=17"
            )
        )
        await self.worker.run_once(102)
        await self.worker.run_once(102)
        self.assertIn("🔥 Одноразовое вложение сохранено", self.transport.sent[0][1])
        self.assertIn("Медиа: фото — сохранено", self.transport.sent[0][1])
        self.assertEqual(self.transport.sent_media, [(1, "photo", b"hidden attachment")])

    async def test_deleted_sticker_is_archived_and_delivered(self):
        await self.enqueue_deleted_media(kind="sticker")
        await self.worker.run_once(102)
        self.assertIn("стикер", self.transport.sent[0][1])
        self.assertEqual(self.transport.sent_media, [(1, "sticker", b"saved attachment")])
        self.assertEqual((await self.sql("SELECT state FROM notifications"))[0]["state"], "sent")

    async def test_deleted_sticker_with_media_disabled_is_reported_not_sent(self):
        await self.enqueue_deleted_media(kind="sticker", media_enabled=False)
        await self.worker.run_once(102)
        self.assertIn("Медиа: стикер — не сохранено", self.transport.sent[0][1])
        self.assertEqual(self.transport.sent_media, [])
        self.assertEqual((await self.sql("SELECT state FROM media"))[0]["state"], "disabled")

    async def test_deleted_sticker_in_event_only_mode_is_not_disclosed(self):
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(notification_mode="event_only"),
        )
        await self.enqueue_deleted_media(kind="sticker")
        await self.worker.run_once(102)
        self.assertIn(
            "Содержимое скрыто настройками уведомлений.", self.transport.sent[0][1]
        )
        self.assertNotIn("стикер", self.transport.sent[0][1])
        self.assertEqual(self.transport.sent_media, [])

    async def test_deleted_media_sent_and_retry_resumes_after_text(self):
        await self.enqueue_deleted_media()
        self.transport.media_error = TimeoutError()
        await self.worker.run_once(102)
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual((await self.sql("SELECT next_part FROM notifications"))[0]["next_part"], 1)
        self.transport.media_error = None
        restarted = NotificationWorker(self.store, self.transport, self.cache, self.barrier)
        await restarted.run_once(104)
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual(self.transport.sent_media, [(1, "video_note", b"saved attachment")] * 2)
        self.assertEqual((await self.sql("SELECT state FROM notifications"))[0]["state"], "sent")

    async def test_deleted_media_waits_for_download_without_spending_retry_budget(self):
        await self.enqueue_deleted_media(ready=False)
        await self.worker.run_once(102)
        self.assertEqual(self.transport.sent, [])
        self.assertEqual((await self.sql("SELECT attempts FROM notifications"))[0]["attempts"], 0)
        await self.store.call(lambda: self.store.db.execute("UPDATE media SET state='oversize'"))
        await self.worker.run_once(104)
        self.assertIn("не сохранено", self.transport.sent[0][1])
        self.assertEqual(self.transport.sent_media, [])

    async def test_mode_reduction_after_text_prevents_media_disclosure(self):
        await self.enqueue_deleted_media()

        async def downgrade():
            await self.store.call(
                self.store.transaction,
                lambda db: self.store.update_settings(notification_mode="event_only"),
            )

        self.transport.after_send = downgrade
        await self.worker.run_once(102)
        self.assertEqual(self.transport.sent_media, [])

    async def test_missing_media_reports_unavailable_and_does_not_send_file(self):
        await self.enqueue_deleted_media()
        (self.store.path.parent / "media" / "abc").unlink()
        await self.worker.run_once(102)
        self.assertIn("файл недоступен", self.transport.sent[1][1])
        self.assertEqual(self.transport.sent_media, [])

    async def test_notification_uses_scoped_label_without_technical_identifiers(self):
        await self.store.call(
            self.store.apply,
            MessageEvent(1, "a", 10, 50, 100, 100, text="old", chat_label="@friend"),
            100,
        )
        await self.store.call(
            self.store.apply, MessageEvent(2, "a", 10, 50, 100, 101, edited=True, text="new"), 101
        )
        await self.worker.run_once(102)
        self.assertEqual(
            self.transport.sent[0][1],
            "✏️ Сообщение изменено · 01.01.1970 00:01 UTC\nЧат: @friend\n\nold → new",
        )
        await self.store.call(
            self.store.apply, DeletionEvent(3, "a", 10, (50,), chat_label="Новое имя"), 103
        )
        await self.worker.run_once(104)
        self.assertIn("Чат: Новое имя", self.transport.sent[1][1])
        self.assertIn("🗑 Сообщение удалено · 01.01.1970 00:01 UTC", self.transport.sent[1][1])
        self.assertNotIn("Событие", self.transport.sent[1][1])
