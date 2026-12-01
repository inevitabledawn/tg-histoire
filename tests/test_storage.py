# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from histoire.events import (
    CapturedMedia,
    ControlEvent,
    DeletionEvent,
    MediaAttachment,
    MessageEvent,
)
from histoire.storage import IdentityConflict, Storage, StorageError


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "archive.sqlite"
        self.store = await Storage(self.path, 1, 2).open()
        await self.store.call(self.store.verify_connection, "a", 1, True, 100)

    async def asyncTearDown(self):
        await self.store.close()
        self.temp.cleanup()

    async def sql(self, sql, params=()):
        return await self.store.call(
            lambda: [dict(row) for row in self.store.db.execute(sql, params)]
        )

    async def select(self, connection="a", chat=10, now=100):
        await self.store.call(
            self.store.transaction,
            lambda db: (
                db.execute(
                    "INSERT OR IGNORE INTO chats(connection_id,chat_id,observed_at) VALUES(?,?,?)",
                    (connection, chat, now),
                ),
                self.store.select_chat(connection, chat, now),
            ),
        )

    def message(
        self,
        update=1,
        *,
        message=1,
        created=100,
        source=100,
        edited=False,
        text="secret",
        connection="a",
        chat=10,
        media=(),
    ):
        return MessageEvent(
            update, connection, chat, message, created, source, edited, text, media=media
        )

    async def test_own_deletion_setting_filters_only_known_owner_messages(self):
        from histoire.commands import handle_command

        await self.select()
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(notification_chat_id=1)
        )
        for number, sender in ((1, 1), (2, 99), (3, None)):
            await self.store.call(
                self.store.apply,
                MessageEvent(number, "a", 10, number, 100, 100, text="test", sender_id=sender),
                100,
            )
        await self.store.call(self.store.apply, DeletionEvent(4, "a", 10, (1, 2, 3)), 101)
        self.assertEqual(len(await self.sql("SELECT * FROM notifications")), 3)
        await self.store.call(
            self.store.transaction,
            lambda db: handle_command(
                self.store, ControlEvent(5, 1, 1, "private", "/settings own_deletions off"), 102
            ),
        )
        self.assertEqual(
            await self.sql("SELECT message_id FROM notifications WHERE state='cancelled'"),
            [{"message_id": 1}],
        )
        for number, sender in ((6, 1), (7, 99), (8, None)):
            await self.store.call(
                self.store.apply,
                MessageEvent(number, "a", 10, number, 103, 103, text="test", sender_id=sender),
                103,
            )
        await self.store.call(self.store.apply, DeletionEvent(9, "a", 10, (6, 7, 8)), 104)
        self.assertEqual(
            await self.sql("SELECT message_id FROM notifications WHERE update_id=9"),
            [{"message_id": 7}, {"message_id": 8}],
        )
        self.assertEqual(
            len(await self.sql("SELECT * FROM messages WHERE deleted_at IS NOT NULL")), 6
        )

    async def test_owner_edits_are_excluded_from_archive(self):
        await self.select()
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(notification_chat_id=1)
        )
        for update, sender in ((1, 1), (2, 99)):
            await self.store.call(
                self.store.apply,
                MessageEvent(
                    update, "a", 10, update, 100, 101, edited=True, text="edited", sender_id=sender
                ),
                101,
            )
        self.assertEqual(await self.sql("SELECT message_id FROM revisions"), [{"message_id": 2}])
        self.assertEqual(await self.sql("SELECT message_id FROM messages"), [{"message_id": 2}])
        notifications = await self.sql("SELECT message_id FROM notifications")
        self.assertEqual(notifications, [{"message_id": 2}])

    async def test_unauthorized_does_not_store_content_or_discovery(self):
        for index, event in enumerate((self.message(connection="foreign"), self.message(chat=-10))):
            if index:
                event = MessageEvent(2, "a", -10, 1, 100, 100, text="secret", chat_type="group")
            result = await self.store.call(self.store.apply, event, 101)
            self.assertEqual(result.outcome, "ignored")
        await self.store.call(self.store.verify_connection, "foreign", 8, True, 101)
        self.assertEqual(await self.sql("SELECT * FROM messages"), [])
        self.assertEqual(await self.sql("SELECT * FROM chats"), [])
        self.assertEqual(
            await self.sql("SELECT * FROM connections WHERE connection_id='foreign'"), []
        )
        self.assertNotIn("secret", str(await self.sql("SELECT * FROM receipts")))

    async def test_discovery_does_not_capture_and_start_does_not_select(self):
        self.assertEqual(
            (await self.store.call(self.store.apply, self.message(), 101)).outcome, "ignored"
        )
        result = await self.store.call(
            self.store.apply,
            ControlEvent(2, 1, 1, "private", "/start"),
            101,
            lambda store, event, now: store.update_settings(notification_chat_id=1),
        )
        self.assertEqual(result.outcome, "applied")
        self.assertEqual(await self.sql("SELECT * FROM messages"), [])
        self.assertEqual((await self.sql("SELECT selected FROM chats"))[0]["selected"], 0)

    async def test_replay_and_identity_conflict(self):
        await self.select()
        self.assertEqual(
            (await self.store.call(self.store.apply, self.message(), 101)).outcome, "applied"
        )
        self.assertEqual(
            (
                await self.store.call(self.store.apply, self.message(text="different body"), 102)
            ).outcome,
            "duplicate",
        )
        with self.assertRaises(IdentityConflict):
            await self.store.call(self.store.apply, self.message(message=2), 103)
        self.assertEqual(len(await self.sql("SELECT * FROM revisions")), 1)

    async def test_new_duplicate_has_no_second_revision_or_notification(self):
        await self.select()
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(notification_chat_id=1)
        )
        await self.store.call(self.store.apply, self.message(1), 101)
        await self.store.call(self.store.apply, self.message(2), 102)
        self.assertEqual(len(await self.sql("SELECT * FROM revisions")), 1)
        self.assertEqual(await self.sql("SELECT * FROM notifications"), [])

    async def test_transaction_rolls_back_command_and_receipt(self):
        def fail(store, event, now):
            store.update_settings(notification_mode="full_text")
            raise RuntimeError("injected")

        with self.assertRaisesRegex(RuntimeError, "injected"):
            await self.store.call(
                self.store.apply, ControlEvent(1, 1, 1, "private", "/settings"), 100, fail
            )
        self.assertEqual(await self.sql("SELECT * FROM receipts"), [])
        self.assertEqual(
            (await self.sql("SELECT notification_mode FROM settings"))[0]["notification_mode"],
            "event_only",
        )

    async def test_archive_error_rolls_back_everything(self):
        await self.select()
        bad = MediaAttachment("document", "private-file", expected_size=-1)
        with self.assertRaises(StorageError):
            await self.store.call(self.store.apply, self.message(media=(bad,)), 101)
        self.assertEqual(await self.sql("SELECT * FROM messages"), [])
        self.assertEqual(await self.sql("SELECT * FROM receipts"), [])

    async def test_sticker_attachment_is_archived_with_media_settings(self):
        await self.select()
        sticker = MediaAttachment(
            "sticker", "private-sticker-file", file_unique_id="unique", expected_size=2048
        )
        result = await self.store.call(self.store.apply, self.message(1, media=(sticker,)), 101)
        self.assertEqual(result.outcome, "applied")
        self.assertEqual(
            await self.sql("SELECT kind,state,expected_size FROM media"),
            [{"kind": "sticker", "state": "disabled", "expected_size": 2048}],
        )
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(media_enabled=True)
        )
        await self.store.call(
            self.store.apply, self.message(2, message=2, media=(sticker,)), 102
        )
        self.assertEqual(
            (await self.sql("SELECT kind,state FROM media ORDER BY id"))[-1],
            {"kind": "sticker", "state": "pending"},
        )
        with self.assertRaisesRegex(StorageError, "invalid_media_metadata"):
            await self.store.call(
                self.store.apply,
                self.message(3, message=3, media=(MediaAttachment("animation", "file"),)),
                103,
            )

    async def test_edit_before_original_and_source_order_ignores_update_id(self):
        await self.select()
        await self.store.call(
            self.store.apply, self.message(900, source=120, edited=True, text="edit"), 120
        )
        await self.store.call(self.store.apply, self.message(1, source=100, text="original"), 121)
        current = await self.store.call(self.store.get_revision, "a", 10, 1)
        self.assertEqual(current["text"], "edit")
        self.assertEqual(
            (await self.sql("SELECT original_missing FROM messages"))[0]["original_missing"], 0
        )
        await self.store.call(
            self.store.apply, self.message(2, source=120, edited=True, text="same-second"), 122
        )
        current = await self.store.call(self.store.get_revision, "a", 10, 1)
        self.assertEqual(current["text"], "same-second")
        self.assertEqual(len(await self.sql("SELECT * FROM revisions")), 3)

    async def test_delete_before_original_never_resurrects_and_is_silent(self):
        await self.select()
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(notification_chat_id=1)
        )
        await self.store.call(self.store.apply, DeletionEvent(1, "a", 10, (7,)), 110)
        await self.store.call(self.store.apply, self.message(2, message=7), 111)
        row = (await self.sql("SELECT * FROM messages"))[0]
        self.assertEqual(row["deleted_at"], 110)
        self.assertEqual(row["created_at"], 100)
        self.assertEqual(await self.sql("SELECT * FROM notifications"), [])
        await self.store.call(self.store.apply, DeletionEvent(3, "a", 10, (7,)), 112)
        self.assertEqual((await self.sql("SELECT deleted_at FROM messages"))[0]["deleted_at"], 110)

    async def test_scopes_and_capture_boundaries(self):
        await self.select()
        await self.store.call(self.store.verify_connection, "b", 1, True, 100)
        await self.select("b", 10)
        await self.select("a", 20)
        for update, connection, chat in ((1, "a", 10), (2, "a", 20), (3, "b", 10)):
            await self.store.call(
                self.store.apply, self.message(update, connection=connection, chat=chat), 101
            )
        self.assertEqual(len(await self.sql("SELECT * FROM messages")), 3)
        await self.store.call(self.store.transaction, lambda db: self.store.pause_chat("a", 10))
        await self.store.call(self.store.apply, DeletionEvent(4, "a", 10, (99,)), 102)
        self.assertEqual(len(await self.sql("SELECT * FROM messages")), 3)
        await self.store.call(
            self.store.transaction, lambda db: self.store.resume_chat("a", 10, 200)
        )
        result = await self.store.call(
            self.store.apply, self.message(5, created=100, source=205, edited=True), 205
        )
        self.assertEqual(result.reason, "outside_capture_window")
        # Unknown-age deletion metadata is deliberately admitted after resume.
        await self.store.call(self.store.apply, DeletionEvent(6, "a", 10, (99,)), 206)
        self.assertEqual(len(await self.sql("SELECT * FROM messages")), 4)

    async def test_retention_checks_creation_not_edit(self):
        await self.select(now=1)
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(retention_days=1)
        )
        result = await self.store.call(
            self.store.apply, self.message(created=10, source=100000, edited=True), 100000
        )
        self.assertEqual(result.reason, "outside_capture_window")
        self.assertEqual(await self.sql("SELECT * FROM revisions"), [])

    async def test_disabled_and_forged_controls(self):
        await self.select()
        await self.store.call(self.store.verify_connection, "a", 1, False, 110)
        self.assertEqual(
            (await self.store.call(self.store.apply, self.message(), 111)).reason,
            "connection_unavailable",
        )
        cases = (
            ControlEvent(2, 8, 1, "private", "/start"),
            ControlEvent(3, 1, 8, "private", "/start"),
            ControlEvent(4, 1, 1, "group", "/start"),
            ControlEvent(5, 1, 1, "private", "/start", business_connection_id="a"),
            ControlEvent(6, None, None, None),
        )
        for event in cases:
            result = await self.store.call(
                self.store.apply, event, 111, lambda *args: self.fail("unauthorized callback")
            )
            self.assertEqual(result.reason, "unauthorized_control")

    async def test_queue_caps_metadata_and_mode_ceilings(self):
        self.store.max_media_jobs = 1
        self.store.max_notification_jobs = 1
        await self.select()
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(media_enabled=True, notification_chat_id=1),
        )
        attachment = MediaAttachment(
            "document", "file", expected_size=5, original_name="../../secret"
        )
        await self.store.call(
            self.store.apply, self.message(1, edited=True, media=(attachment, attachment)), 101
        )
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(notification_mode="full_text"),
        )
        await self.store.call(self.store.apply, self.message(2, edited=True), 102)
        self.assertEqual(
            [r["state"] for r in await self.sql("SELECT state FROM media ORDER BY id")],
            ["pending", "queue_full"],
        )
        self.assertEqual(
            (await self.sql("SELECT mode_ceiling FROM notifications"))[0]["mode_ceiling"],
            "event_only",
        )
        self.assertEqual(
            (await self.sql("SELECT missed_notifications FROM settings"))[0][
                "missed_notifications"
            ],
            1,
        )
        self.assertNotIn("text", (await self.sql("SELECT * FROM notifications"))[0])

    async def test_reply_capture_attaches_hidden_media_to_original_once(self):
        await self.select()
        await self.store.call(
            self.store.transaction,
            lambda db: self.store.update_settings(notification_chat_id=1),
        )
        attachment = MediaAttachment("photo", "file", "unique", 5)
        capture = CapturedMedia(1, 100, (attachment,), "hidden caption", 99)
        reply = MessageEvent(2, "a", 10, 2, 101, 101, text=".", capture=capture)
        self.assertEqual((await self.store.call(self.store.apply, reply, 101)).outcome, "applied")
        self.assertEqual(
            await self.sql("SELECT message_id,caption FROM revisions ORDER BY id"),
            [{"message_id": 2, "caption": None}, {"message_id": 1, "caption": "hidden caption"}],
        )
        self.assertEqual(
            await self.sql("SELECT message_id,file_id,state,urgent FROM media"),
            [{"message_id": 1, "file_id": "file", "state": "disabled", "urgent": 1}],
        )
        self.assertEqual(
            await self.sql("SELECT message_id,kind,revision_id FROM notifications"),
            [{"message_id": 1, "kind": "view_once", "revision_id": 2}],
        )
        self.assertEqual(
            await self.sql("SELECT sender_id FROM messages WHERE message_id=1"), [{"sender_id": 99}]
        )
        again = MessageEvent(3, "a", 10, 3, 102, 102, text=".", capture=capture)
        await self.store.call(self.store.apply, again, 102)
        self.assertEqual(len(await self.sql("SELECT * FROM media")), 1)
        self.assertEqual(len(await self.sql("SELECT * FROM notifications")), 1)

    async def test_owner_sent_view_once_stays_stripped(self):
        await self.select()
        attachment = MediaAttachment("photo", "file", "unique", 5)
        capture = CapturedMedia(1, 100, (attachment,), None, 1)
        reply = MessageEvent(2, "a", 10, 2, 101, 101, text=".", capture=capture)
        await self.store.call(self.store.apply, reply, 101)
        self.assertEqual(await self.sql("SELECT * FROM media"), [])
        self.assertEqual(
            await self.sql("SELECT message_id FROM messages ORDER BY message_id"),
            [{"message_id": 2}],
        )

    async def test_purge_barrier_blocks_capture_and_resume(self):
        await self.select()
        await self.store.call(
            self.store.transaction,
            lambda db: db.execute(
                "INSERT INTO purge_operations VALUES('op','a',10,1,'draining',100)"
            ),
        )
        result = await self.store.call(self.store.apply, self.message(), 101)
        self.assertEqual(result.reason, "scope_inactive")
        with self.assertRaisesRegex(StorageError, "purge_incomplete"):
            await self.store.call(
                self.store.transaction, lambda db: self.store.resume_chat("a", 10, 102)
            )

    async def test_single_worker_and_identity_binding(self):
        with self.assertRaises(StorageError):
            _ = self.store.db
        names = await asyncio.gather(
            *(self.store.call(lambda: __import__("threading").get_ident()) for _ in range(8))
        )
        self.assertEqual(len(set(names)), 1)
        await self.store.close()
        other = Storage(self.path, 9, 2)
        try:
            with self.assertRaisesRegex(StorageError, "installation_identity_mismatch"):
                await other.open()
        finally:
            await other.close()
        self.store = await Storage(self.path, 1, 2).open()
        self.assertEqual((await self.sql("SELECT owner_id FROM installation"))[0]["owner_id"], 1)

    async def test_foreign_keys_and_newer_schema_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            await self.store.call(
                self.store.transaction,
                lambda db: db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at) VALUES('missing',10,1)"
                ),
            )
        await self.store.call(lambda: self.store.db.execute("PRAGMA user_version=10"))
        await self.store.close()
        self.store = Storage(self.path, 1, 2)
        with self.assertRaisesRegex(StorageError, "unsupported_schema_version"):
            await self.store.open()


def create_v1_database(path: Path) -> dict[str, list[dict]]:
    """A populated pre-upgrade installation, built from the immutable v1 SQL."""
    migration = Path(__file__).parents[1] / "src/histoire/migrations/001_initial.sql"
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        db.executescript(migration.read_text())
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO installation VALUES(1,1,2,1)")
        db.execute("INSERT INTO settings VALUES(1,30,'full_text',1,1,4)")
        db.execute("INSERT INTO connections VALUES('c',1,1,100)")
        db.execute("INSERT INTO chats VALUES('c',10,1,0,100,100,3)")
        db.execute("INSERT INTO messages VALUES('c',10,7,100,100,110,0,11,105,11)")
        db.execute(
            "INSERT INTO revisions VALUES(11,'c',10,7,12,105,'edit','secret','caption','album')"
        )
        db.execute("INSERT INTO receipts VALUES(2,12,'MessageEvent','metadata',100,'applied',NULL)")
        db.execute(
            "INSERT INTO notifications VALUES(21,'c',10,7,11,'delete',13,3,'full_text',"
            "'sending',2,120,110,'retry_required')"
        )
        db.execute(
            "INSERT INTO media VALUES(31,11,0,'c',10,7,3,'video','file','unique','name',"
            "'video/mp4',"
            "3,3,'media/abc','ready',0,1,100,NULL)"
        )
        db.execute("UPDATE sqlite_sequence SET seq=99 WHERE name='media'")
        db.execute("INSERT INTO purge_requests VALUES('digest',1,1,'c',10,400,0)")
        db.execute("INSERT INTO purge_operations VALUES('operation','c',10,2,'complete',90)")
        db.execute(
            "INSERT INTO file_cleanup VALUES(1,'media/def','c',10,NULL,'pending',2,130,NULL)"
        )
        names = (
            "installation",
            "settings",
            "connections",
            "chats",
            "messages",
            "revisions",
            "receipts",
            "notifications",
            "media",
            "purge_requests",
            "purge_operations",
            "file_cleanup",
        )
        return {name: [dict(row) for row in db.execute(f"SELECT * FROM {name}")] for name in names}


def create_v6_database(path: Path) -> None:
    """Upgrade the populated v1 fixture through the immutable v2-v6 migrations."""
    create_v1_database(path)
    migrations = Path(__file__).parents[1] / "src/histoire/migrations"
    with sqlite3.connect(path) as db:
        for target in range(2, 7):
            db.executescript(next(migrations.glob(f"{target:03d}_*.sql")).read_text())
        db.execute("PRAGMA user_version=6")


def create_v7_database(path: Path) -> None:
    """Upgrade the populated v1 fixture through the immutable v2-v7 migrations."""
    create_v6_database(path)
    migrations = Path(__file__).parents[1] / "src/histoire/migrations"
    with sqlite3.connect(path) as db:
        db.executescript(next(migrations.glob("007_*.sql")).read_text())
        db.execute("PRAGMA user_version=7")


def create_v8_database(path: Path) -> None:
    """Upgrade the populated v1 fixture through the immutable v2-v8 migrations."""
    create_v7_database(path)
    migrations = Path(__file__).parents[1] / "src/histoire/migrations"
    with sqlite3.connect(path) as db:
        db.executescript(next(migrations.glob("008_*.sql")).read_text())
        db.execute("PRAGMA user_version=8")


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_v1_rows_and_foreign_keys_survive_current_upgrade(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "archive.db"
            before = create_v1_database(path)
            async with Storage(path, 1, 2) as store:

                def check():
                    db = store.db
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    for table, rows in before.items():
                        expected = [dict(row) for row in rows]
                        if table == "installation":
                            expected[0]["schema_version"] = 9
                        if table == "settings":
                            expected[0]["notify_own_deletions"] = 1
                        if table == "messages":
                            expected[0]["sender_id"] = None
                        if table == "chats":
                            expected[0]["display_name"] = None
                        if table == "notifications":
                            expected[0]["next_part"] = 0
                        if table == "media":
                            expected[0]["urgent"] = 0
                        actual = [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
                        self.assertEqual(actual, expected, table)
                    indexes = {row["name"] for row in db.execute("PRAGMA index_list('media')")}
                    self.assertIn("media_pending", indexes)

                await store.call(check)
                await store.call(
                    store.apply,
                    MessageEvent(
                        14,
                        "c",
                        10,
                        8,
                        111,
                        111,
                        edited=True,
                        media=(MediaAttachment("video_note", "round-video", expected_size=4),),
                    ),
                    120,
                )
                media = await store.call(
                    lambda: dict(
                        store.db.execute(
                            "SELECT id,kind FROM media WHERE file_id='round-video'"
                        ).fetchone()
                    )
                )
                self.assertGreater(media["id"], 99)
                self.assertEqual(media["kind"], "video_note")
                with self.assertRaises(sqlite3.IntegrityError):
                    await store.call(
                        lambda: store.db.execute("UPDATE notifications SET next_part=-1")
                    )

    async def test_failed_current_upgrade_rolls_back_entire_migration(self):
        from unittest.mock import patch

        for failed_migration in ("006_", "007_", "008_", "009_"):
            with (
                self.subTest(failed_migration=failed_migration),
                tempfile.TemporaryDirectory() as temporary,
            ):
                path = Path(temporary) / "archive.db"
                before = create_v1_database(path)
                original = Path.read_text

                def broken_migration(
                    path, *args, _failed=failed_migration, _original=original, **kwargs
                ):
                    script = _original(path, *args, **kwargs)
                    return (
                        script + "\nSELECT * FROM migration_failure;"
                        if path.name.startswith(_failed)
                        else script
                    )

                store = Storage(path, 1, 2)
                try:
                    with patch.object(Path, "read_text", broken_migration):
                        with self.assertRaises(sqlite3.OperationalError):
                            await store.open()
                finally:
                    await store.close()
                with sqlite3.connect(path) as db:
                    db.row_factory = sqlite3.Row
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    for table, expected in before.items():
                        self.assertEqual(
                            [dict(row) for row in db.execute(f"SELECT * FROM {table}")], expected
                        )
                    self.assertNotIn(
                        "next_part",
                        {r["name"] for r in db.execute("PRAGMA table_info(notifications)")},
                    )
                    media_sql = db.execute(
                        "SELECT sql FROM sqlite_schema WHERE type='table' AND name='media'"
                    ).fetchone()["sql"]
                    self.assertNotIn("sticker", media_sql)
                async with Storage(path, 1, 2) as recovered:
                    self.assertEqual(
                        await recovered.call(
                            lambda: recovered.db.execute("PRAGMA user_version").fetchone()[0]
                        ),
                        9,
                    )

    async def test_v6_to_v7_preserves_populated_media_and_accepts_sticker(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "archive.db"
            create_v6_database(path)
            with sqlite3.connect(path) as db:
                db.row_factory = sqlite3.Row
                before = {
                    name: [dict(row) for row in db.execute(f"SELECT * FROM {name}")]
                    for name in (
                        "installation",
                        "settings",
                        "connections",
                        "chats",
                        "messages",
                        "revisions",
                        "receipts",
                        "notifications",
                        "media",
                        "purge_requests",
                        "purge_operations",
                        "file_cleanup",
                    )
                }
                self.assertEqual(
                    db.execute("SELECT seq FROM sqlite_sequence WHERE name='media'").fetchone()[0],
                    99,
                )

            async with Storage(path, 1, 2) as store:

                def upgraded():
                    db = store.db
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    for table, rows in before.items():
                        expected = [dict(row) for row in rows]
                        if table == "installation":
                            expected[0]["schema_version"] = 9
                        if table == "media":
                            expected[0]["urgent"] = 0
                        self.assertEqual(
                            [dict(row) for row in db.execute(f"SELECT * FROM {table}")],
                            expected,
                            table,
                        )
                    self.assertIn(
                        "media_pending",
                        {row["name"] for row in db.execute("PRAGMA index_list('media')")},
                    )
                    media_sql = db.execute(
                        "SELECT sql FROM sqlite_schema WHERE type='table' AND name='media'"
                    ).fetchone()["sql"]
                    self.assertIn("'sticker'", media_sql)
                    self.assertIn("urgent", media_sql)
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(
                            "INSERT INTO media(revision_id,attachment_index,connection_id,"
                            "chat_id,message_id,generation,kind,file_id,state,next_attempt_at) "
                            "VALUES(11,1,'c',10,7,3,'animation','file','pending',0)"
                        )

                await store.call(upgraded)
                capture_since = await store.call(
                    lambda: store.db.execute(
                        "SELECT capture_since FROM capture_policy WHERE singleton=1"
                    ).fetchone()[0]
                )
                result = await store.call(
                    store.apply,
                    MessageEvent(
                        15,
                        "c",
                        10,
                        8,
                        capture_since + 1,
                        capture_since + 1,
                        media=(
                            MediaAttachment(
                                "sticker", "private-sticker-file", expected_size=321
                            ),
                        ),
                    ),
                    capture_since + 2,
                )
                self.assertEqual(result.outcome, "applied")
                sticker = await store.call(
                    lambda: dict(
                        store.db.execute(
                            "SELECT id,kind,state,expected_size,urgent FROM media "
                            "WHERE file_id='private-sticker-file'"
                        ).fetchone()
                    )
                )
                self.assertEqual(
                    sticker,
                    {
                        "id": 100,
                        "kind": "sticker",
                        "state": "pending",
                        "expected_size": 321,
                        "urgent": 0,
                    },
                )

    def test_v6_to_v7_preserves_empty_media_sequence(self):
        async def check():
            with tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "archive.db"
                create_v6_database(path)
                with sqlite3.connect(path) as db:
                    db.execute("DELETE FROM media")
                    db.execute("UPDATE sqlite_sequence SET seq=500 WHERE name='media'")
                async with Storage(path, 1, 2) as store:
                    sequence = await store.call(
                        lambda: store.db.execute(
                            "SELECT seq FROM sqlite_sequence WHERE name='media'"
                        ).fetchone()[0]
                    )
                    self.assertEqual(sequence, 500)
                    rowid = await store.call(
                        lambda: store.db.execute(
                            "INSERT INTO media(revision_id,attachment_index,connection_id,"
                            "chat_id,message_id,generation,kind,file_id,state,next_attempt_at) "
                            "VALUES(11,0,'c',10,7,3,'sticker','new-sticker','pending',0)"
                        ).lastrowid
                    )
                    self.assertEqual(rowid, 501)

        asyncio.run(check())

    async def test_v7_upgrade_keeps_rows_and_adds_urgent(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "archive.db"
            create_v7_database(path)
            with sqlite3.connect(path) as db:
                db.row_factory = sqlite3.Row
                before = [dict(row) for row in db.execute("SELECT * FROM media")]
            async with Storage(path, 1, 2) as store:

                def check():
                    db = store.db
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual(
                        [dict(row) for row in db.execute("SELECT * FROM media")],
                        [{**row, "urgent": 0} for row in before],
                    )
                    self.assertEqual(
                        db.execute("SELECT schema_version FROM installation").fetchone()[0], 9
                    )
                    media_sql = db.execute(
                        "SELECT sql FROM sqlite_schema WHERE type='table' AND name='media'"
                    ).fetchone()["sql"]
                    self.assertIn("urgent", media_sql)

                await store.call(check)

    async def test_v8_to_v9_adds_view_once_notification_kind(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "archive.db"
            create_v8_database(path)
            with sqlite3.connect(path) as db:
                db.row_factory = sqlite3.Row
                before = [dict(row) for row in db.execute("SELECT * FROM notifications")]
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(
                        "INSERT INTO notifications(connection_id,chat_id,message_id,kind,"
                        "update_id,generation,mode_ceiling,next_attempt_at,created_at) "
                        "VALUES('c',10,7,'view_once',99,1,'event_only',0,0)"
                    )
            async with Storage(path, 1, 2) as store:

                def check():
                    db = store.db
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)
                    self.assertEqual(
                        [dict(row) for row in db.execute("SELECT * FROM notifications")], before
                    )
                    db.execute(
                        "INSERT INTO notifications(connection_id,chat_id,message_id,kind,"
                        "update_id,generation,mode_ceiling,next_attempt_at,created_at) "
                        "VALUES('c',10,7,'view_once',99,1,'event_only',0,0)"
                    )

                await store.call(check)

    async def test_foreign_installation_is_rejected_before_upgrade(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "archive.db"
            create_v1_database(path)
            store = Storage(path, 99, 2)
            try:
                with self.assertRaisesRegex(StorageError, "installation_identity_mismatch"):
                    await store.open()
            finally:
                await store.close()
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(
                    db.execute("SELECT schema_version FROM installation").fetchone()[0], 1
                )


def test_v2_to_current_preserves_archive_and_adds_empty_label(tmp_path):
    path = tmp_path / "archive.db"
    create_v1_database(path)
    with sqlite3.connect(path) as db:
        db.executescript(
            (
                Path(__file__).parents[1] / "src/histoire/migrations/002_media_delivery.sql"
            ).read_text()
        )
        db.execute("PRAGMA user_version=2")
        db.execute("UPDATE notifications SET next_part=1")

    async def check():
        async with Storage(path, 1, 2) as store:
            assert (
                await store.call(lambda: store.db.execute("PRAGMA user_version").fetchone()[0]) == 9
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT display_name FROM chats").fetchone()[0]
                )
                is None
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT next_part FROM notifications").fetchone()[0]
                )
                == 1
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT text FROM revisions").fetchone()[0]
                )
                == "secret"
            )
            assert (
                await store.call(lambda: store.db.execute("PRAGMA foreign_key_check").fetchall())
                == []
            )

    asyncio.run(check())


def test_unselected_chat_does_not_persist_profile_label(tmp_path):
    async def check():
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            result = await store.call(
                store.apply,
                MessageEvent(1, "c", 10, 1, 100, 100, text="private", chat_label="PRIVATE_NAME"),
                100,
            )
            assert result.outcome == "ignored"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT display_name FROM chats").fetchone()[0]
                )
                is None
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                )
                == 0
            )

    asyncio.run(check())


def test_own_bot_chat_never_archives_even_if_selected(tmp_path):
    async def check():
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            first = await store.call(
                store.apply,
                MessageEvent(
                    1,
                    "c",
                    2,
                    1,
                    100,
                    100,
                    text="private",
                    media=(MediaAttachment("photo", "file"),),
                    chat_label="BOT_NAME",
                ),
                100,
            )
            assert first.reason == "own_bot_chat_excluded"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
                )
                == 0
            )
            await store.call(
                store.transaction,
                lambda db: db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at,selected,capture_start) "
                    "VALUES('c',2,100,1,100)"
                ),
            )
            assert await store.call(store.eligible_scope, "c", 2) is None
            with unittest.TestCase().assertRaisesRegex(StorageError, "own_bot_chat_excluded"):
                await store.call(store.transaction, lambda db: store.select_chat("c", 2, 100))
            for event in (
                MessageEvent(2, "c", 2, 1, 100, 101, edited=True, text="edited"),
                DeletionEvent(3, "c", 2, (1,)),
            ):
                result = await store.call(store.apply, event, 101)
                assert result.reason == "own_bot_chat_excluded"
            for table in ("messages", "revisions", "media", "notifications"):
                count = await store.call(
                    lambda table=table: store.db.execute(
                        "SELECT COUNT(*) FROM " + table
                    ).fetchone()[0]
                )
                assert count == 0
            # Owner commands still work: their private chat ID is the owner's, not the bot's.
            result = await store.call(
                store.apply,
                ControlEvent(4, 1, 1, "private", text="/status"),
                102,
                command=lambda store, event, now: "ok",
            )
            assert result.command_result == "ok"

    asyncio.run(check())


def test_startup_disables_legacy_self_capture_and_cancels_jobs(tmp_path):
    async def check():
        path = tmp_path / "archive.db"
        async with Storage(path, 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)

            def seed(db):
                db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at,selected,capture_start) "
                    "VALUES('c',2,100,1,100)"
                )
                db.execute(
                    "INSERT INTO messages(connection_id,chat_id,message_id,"
                    "created_at,first_seen_at,original_missing) VALUES('c',2,1,100,100,0)"
                )
                db.execute(
                    "INSERT INTO revisions(id,connection_id,chat_id,message_id,"
                    "update_id,source_at,kind,text) "
                    "VALUES(1,'c',2,1,1,100,'new','preserve existing')"
                )
                db.execute(
                    "INSERT INTO notifications(connection_id,chat_id,message_id,revision_id,"
                    "kind,update_id,generation,mode_ceiling,next_attempt_at,created_at) "
                    "VALUES('c',2,1,1,'delete',2,0,'full_text',100,100)"
                )
                db.execute(
                    "INSERT INTO media(revision_id,attachment_index,connection_id,chat_id,"
                    "message_id,generation,kind,file_id,state,next_attempt_at) "
                    "VALUES(1,0,'c',2,1,0,'photo','file','pending',100)"
                )

            await store.call(store.transaction, seed)
        async with Storage(path, 1, 2) as reopened:
            assert await reopened.call(
                lambda: tuple(reopened.db.execute("SELECT selected,paused FROM chats").fetchone())
            ) == (0, 1)
            assert (
                await reopened.call(
                    lambda: reopened.db.execute("SELECT state FROM notifications").fetchone()[0]
                )
                == "cancelled"
            )
            assert (
                await reopened.call(
                    lambda: reopened.db.execute("SELECT state FROM media").fetchone()[0]
                )
                == "cancelled"
            )
            assert (
                await reopened.call(
                    lambda: reopened.db.execute("SELECT text FROM revisions").fetchone()[0]
                )
                == "preserve existing"
            )

    asyncio.run(check())


class AutomaticCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "archive.db"
        self.store = await Storage(self.path, 1, 2).open()
        await self.store.call(self.store.verify_connection, "own", 1, True, 100)
        await self.store.call(
            lambda: self.store.db.execute("UPDATE capture_policy SET capture_since=100,paused=0")
        )

    async def asyncTearDown(self):
        await self.store.close()
        self.temporary.cleanup()

    async def rows(self, table):
        return await self.store.call(
            lambda: [dict(r) for r in self.store.db.execute(f"SELECT * FROM {table}")]
        )

    async def test_first_received_message_and_edit_capture_without_selection(self):
        result = await self.store.call(
            self.store.apply, MessageEvent(1, "own", 10, 7, 101, 101, text="first"), 105
        )
        self.assertEqual(result.outcome, "applied")
        self.assertEqual((await self.rows("messages"))[0]["created_at"], 101)
        scope = (await self.rows("chats"))[0]
        self.assertEqual((scope["selected"], scope["capture_start"]), (1, 100))
        result = await self.store.call(
            self.store.apply, MessageEvent(2, "own", 11, 8, 102, 104, edited=True, text="edit"), 105
        )
        self.assertEqual(result.outcome, "applied")
        self.assertEqual(len(await self.rows("messages")), 2)

    async def test_old_edits_do_not_enable_historical_content(self):
        result = await self.store.call(
            self.store.apply,
            MessageEvent(1, "own", 10, 7, 99, 105, edited=True, text="old secret"),
            105,
        )
        self.assertEqual(result.outcome, "ignored")
        self.assertEqual(await self.rows("messages"), [])
        self.assertEqual((await self.rows("chats"))[0]["selected"], 0)
        await self.store.call(self.store.apply, MessageEvent(2, "own", 10, 8, 106, 106), 106)
        await self.store.call(
            self.store.apply,
            MessageEvent(3, "own", 10, 7, 99, 107, edited=True, text="still old"),
            107,
        )
        self.assertEqual([r["message_id"] for r in await self.rows("messages")], [8])

    async def test_authorization_and_self_exclusion_precede_auto_capture(self):
        await self.store.call(self.store.verify_connection, "disabled", 1, False, 100)
        await self.store.call(self.store.verify_connection, "foreign", 9, True, 100)
        events = (
            MessageEvent(1, "foreign", 10, 7, 101, 101, text="foreign"),
            MessageEvent(2, "disabled", 10, 7, 101, 101, text="disabled"),
            MessageEvent(3, "own", -10, 7, 101, 101, text="group", chat_type="group"),
            MessageEvent(4, "own", 2, 7, 101, 101, text="self"),
            DeletionEvent(5, "own", 2, (7,)),
        )
        for event in events:
            self.assertEqual(
                (await self.store.call(self.store.apply, event, 105)).outcome, "ignored"
            )
        self.assertEqual(await self.rows("chats"), [])
        self.assertEqual(await self.rows("messages"), [])

    async def test_unknown_deletion_creates_silent_scoped_metadata(self):
        await self.store.call(
            self.store.transaction, lambda db: self.store.update_settings(notification_chat_id=1)
        )
        result = await self.store.call(self.store.apply, DeletionEvent(1, "own", 10, (7,)), 105)
        self.assertEqual(result.outcome, "applied")
        message = (await self.rows("messages"))[0]
        self.assertIsNone(message["created_at"])
        self.assertEqual((message["deleted_at"], message["first_seen_at"]), (105, 105))
        self.assertEqual(await self.rows("notifications"), [])
        self.assertEqual(await self.rows("revisions"), [])
        await self.store.call(
            self.store.apply,
            MessageEvent(2, "own", 10, 7, 99, 106, edited=True, text="before epoch"),
            106,
        )
        self.assertEqual(await self.rows("revisions"), [])

    async def test_paused_chat_is_not_auto_resumed_after_restart(self):
        await self.store.call(self.store.apply, MessageEvent(1, "own", 10, 7, 101, 101), 101)
        await self.store.call(
            self.store.transaction, lambda db: self.store.pause_chat("own", 10, deselect=True)
        )
        await self.store.close()
        self.store = await Storage(self.path, 1, 2).open()
        result = await self.store.call(
            self.store.apply, MessageEvent(2, "own", 10, 8, 102, 102), 103
        )
        self.assertEqual(result.outcome, "ignored")
        self.assertEqual((await self.rows("capture_policy"))[0]["capture_since"], 100)
        self.assertEqual([r["message_id"] for r in await self.rows("messages")], [7])

    async def test_resume_all_enforces_new_boundary_and_skips_disabled_self(self):
        await self.store.call(self.store.apply, MessageEvent(1, "own", 10, 7, 101, 101), 101)
        await self.store.call(self.store.transaction, lambda db: self.store.pause_chat("own", 10))
        generation = (await self.rows("chats"))[0]["generation"]
        await self.store.call(self.store.verify_connection, "disabled", 1, False, 100)
        await self.store.call(
            self.store.transaction,
            lambda db: (
                db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at,paused) "
                    "VALUES('disabled',11,100,1)"
                ),
                db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at,paused) "
                    "VALUES('own',2,100,1)"
                ),
                db.execute("UPDATE capture_policy SET paused=1"),
            ),
        )
        count = await self.store.call(self.store.transaction, lambda db: self.store.resume_all(200))
        self.assertEqual(count, 1)
        scopes = {(r["connection_id"], r["chat_id"]): r for r in await self.rows("chats")}
        self.assertEqual(
            (scopes["own", 10]["capture_start"], scopes["own", 10]["generation"]),
            (201, generation + 1),
        )
        self.assertEqual(scopes["own", 2]["paused"], 1)
        self.assertEqual(scopes["disabled", 11]["paused"], 1)
        result = await self.store.call(
            self.store.apply, MessageEvent(2, "own", 10, 7, 101, 201, edited=True, text="old"), 201
        )
        self.assertEqual(result.reason, "outside_capture_window")
        same_second = await self.store.call(
            self.store.apply, MessageEvent(4, "own", 12, 9, 200, 201), 201
        )
        self.assertEqual(same_second.outcome, "ignored")
        await self.store.call(self.store.apply, MessageEvent(3, "own", 12, 8, 201, 201), 202)
        self.assertEqual([r["message_id"] for r in await self.rows("messages")], [7, 8])

    async def test_global_pause_blocks_existing_jobs_and_unknown_chats(self):
        await self.store.call(self.store.apply, MessageEvent(1, "own", 10, 7, 101, 101), 101)
        await self.store.call(lambda: self.store.db.execute("UPDATE capture_policy SET paused=1"))
        scope = await self.store.call(self.store.eligible_scope, "own", 10)
        self.assertIsNone(scope)
        for event in (MessageEvent(2, "own", 11, 8, 102, 102), DeletionEvent(3, "own", 12, (9,))):
            self.assertEqual(
                (await self.store.call(self.store.apply, event, 103)).outcome, "ignored"
            )
        self.assertEqual(len(await self.rows("chats")), 1)
        await self.store.call(
            lambda: self.store.db.execute(
                "INSERT INTO purge_operations VALUES('op',NULL,NULL,NULL,'cleaning',100)"
            )
        )
        with self.assertRaisesRegex(StorageError, "purge_incomplete"):
            await self.store.call(self.store.transaction, lambda db: self.store.resume_all(200))
        self.assertEqual((await self.rows("capture_policy"))[0]["paused"], 1)

    async def test_restored_marker_initializes_policy_paused_only_once(self):
        await self.store.close()
        self.path.unlink()
        for suffix in ("-wal", "-shm"):
            self.path.with_name(self.path.name + suffix).unlink(missing_ok=True)
        (self.path.parent / "RESTORED.txt").write_text("restored offline snapshot")
        self.store = await Storage(self.path, 1, 2).open()
        self.assertEqual((await self.rows("capture_policy"))[0]["paused"], 1)
        await self.store.call(self.store.transaction, lambda db: self.store.resume_all(200))
        await self.store.close()
        self.store = await Storage(self.path, 1, 2).open()
        self.assertEqual((await self.rows("capture_policy"))[0]["paused"], 0)
        self.assertEqual((await self.rows("capture_policy"))[0]["capture_since"], 201)


def test_upgrade_preserves_legacy_global_pause_signals(tmp_path):
    migrations = Path(__file__).parents[1] / "src/histoire/migrations"
    for case, global_phase, scope_paused in (
        ("incomplete_purge", "draining", False),
        ("completed_purge", "complete", False),
        ("paused_scopes", None, True),
    ):
        path = tmp_path / (case + ".db")
        create_v1_database(path)
        with sqlite3.connect(path) as db:
            for target in (2, 3):
                db.executescript(next(migrations.glob(f"{target:03d}_*.sql")).read_text())
            db.execute("PRAGMA user_version=3")
            if global_phase:
                db.execute(
                    "INSERT INTO purge_operations VALUES('global',NULL,NULL,NULL,?,100)",
                    (global_phase,),
                )
            if scope_paused:
                db.execute("UPDATE chats SET paused=1")

        async def check(path=path):
            async with Storage(path, 1, 2) as store:
                assert (
                    await store.call(
                        lambda: store.db.execute("SELECT paused FROM capture_policy").fetchone()[0]
                    )
                    == 1
                )
                await store.call(
                    lambda: store.db.execute("UPDATE purge_operations SET phase='complete'")
                )
            async with Storage(path, 1, 2) as reopened:
                policy = await reopened.call(
                    lambda: reopened.db.execute("SELECT * FROM capture_policy").fetchone()
                )
                assert policy["paused"] == 1
                result = await reopened.call(
                    reopened.apply,
                    MessageEvent(
                        999, "c", 11, 8, policy["capture_since"] + 1, policy["capture_since"] + 1
                    ),
                    policy["capture_since"] + 2,
                )
                assert result.outcome == "ignored"

        asyncio.run(check())


def test_unlimited_retention_admits_old_content_with_capture_boundary(tmp_path):
    async def scenario():
        async with Storage(tmp_path / "archive.db", 1, 2, default_retention_days=0) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(
                lambda: store.db.execute("UPDATE capture_policy SET capture_since=100")
            )
            result = await store.call(
                store.apply, MessageEvent(1, "c", 10, 7, 101, 101, text="old retained"), 100000000
            )
            assert result.outcome == "applied"
            result = await store.call(
                store.apply,
                MessageEvent(2, "c", 10, 8, 99, 110, edited=True, text="before epoch"),
                100000000,
            )
            assert result.reason == "outside_capture_window"
            await store.call(store.transaction, lambda db: store.update_settings(retention_days=1))
            result = await store.call(
                store.apply, MessageEvent(3, "c", 10, 9, 102, 102, text="expired"), 100000000
            )
            assert result.reason == "outside_capture_window"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                )
                == 1
            )

    asyncio.run(scenario())


def test_v4_to_v5_preserves_settings_and_allows_forever(tmp_path):
    path = tmp_path / "archive.db"
    create_v1_database(path)
    migrations = Path(__file__).parents[1] / "src/histoire/migrations"
    with sqlite3.connect(path) as db:
        for target in (2, 3, 4):
            db.executescript(next(migrations.glob(f"{target:03d}_*.sql")).read_text())
        db.execute("PRAGMA user_version=4")
        db.execute("INSERT INTO capture_policy VALUES(1,100,0)")
        db.execute(
            "UPDATE settings SET retention_days=125,notification_mode='off',"
            "media_enabled=0,missed_notifications=17"
        )
        expected = db.execute("SELECT * FROM settings").fetchone()

    async def check():
        async with Storage(path, 1, 2) as store:
            actual = await store.call(
                lambda: tuple(store.db.execute("SELECT * FROM settings").fetchone())
            )
            assert actual == (*expected, 1)
            assert (
                await store.call(lambda: store.db.execute("PRAGMA user_version").fetchone()[0]) == 9
            )
            assert (
                await store.call(lambda: store.db.execute("PRAGMA foreign_key_check").fetchall())
                == []
            )
            await store.call(store.transaction, lambda db: store.update_settings(retention_days=0))
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT retention_days FROM settings").fetchone()[0]
                )
                == 0
            )
            for value in (-1, 3651):
                with unittest.TestCase().assertRaises(sqlite3.IntegrityError):
                    await store.call(
                        lambda value=value: store.db.execute(
                            "UPDATE settings SET retention_days=?", (value,)
                        )
                    )

    asyncio.run(check())
