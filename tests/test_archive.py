# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from histoire.archive import ArchiveDocument, archive_command
from histoire.events import ControlEvent
from histoire.storage import Storage

NOW = 1_800_000_000


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.store = await Storage(Path(self.temp.name) / "archive.db", 1, 2).open()
        self.update_id = 0

    async def asyncTearDown(self) -> None:
        await self.store.close()
        self.temp.cleanup()

    async def sql(self, statement: str, args: tuple[object, ...] = ()) -> None:
        await self.store.call(self.store.transaction, lambda db: db.execute(statement, args))

    async def seed(
        self,
        text: str = "Текст",
        *,
        caption: str | None = None,
        connection: str = "a",
        chat: int = 10,
        message: int | None = None,
        source: int = NOW,
        created: int = NOW,
        label: str = "Олександр",
    ) -> int:
        self.update_id += 1
        update = self.update_id
        message = update if message is None else message

        def insert(db: sqlite3.Connection) -> int:
            db.execute("INSERT OR IGNORE INTO connections VALUES(?,1,1,?)", (connection, NOW))
            db.execute(
                "INSERT OR IGNORE INTO chats(connection_id,chat_id,selected,paused,"
                "observed_at,capture_start,display_name) VALUES(?,?,1,0,?,0,?)",
                (connection, chat, NOW, label),
            )
            db.execute(
                "INSERT OR IGNORE INTO messages(connection_id,chat_id,message_id,created_at,"
                "first_seen_at,original_missing) VALUES(?,?,?,?,?,0)",
                (connection, chat, message, created, NOW),
            )
            row = db.execute(
                "INSERT INTO revisions(connection_id,chat_id,message_id,update_id,"
                "source_at,kind,text,caption) VALUES(?,?,?,?,?,'edit',?,?) RETURNING id",
                (connection, chat, message, update, source, text, caption),
            ).fetchone()
            return int(row[0])

        return await self.store.call(self.store.transaction, insert)

    async def command(self, command: str, args: list[str] | None = None) -> str | ArchiveDocument:
        return await self.store.call(
            self.store.transaction, lambda db: archive_command(self.store, command, args or [], NOW)
        )

    def references(self, response: str | ArchiveDocument) -> list[int]:
        self.assertIsInstance(response, str)
        assert isinstance(response, str)
        return [int(value) for value in re.findall(r"Версия (\d+) ·", response)]

    def cursor(self, response: str, command: str = "search") -> int | None:
        found = re.search(r"Далее: /" + command + r" (?:\d+ )?after (\d+)", response)
        return int(found[1]) if found else None

    async def test_cyrillic_casefold_literal_symbols_and_caption_search(self) -> None:
        first = await self.seed("ПРИВІТ, ЄВРОПА 100%_ {name}")
        second = await self.seed("other", caption="Straße та ПРИВІТ")
        self.assertEqual(
            self.references(await self.command("/search", ["привіт"])), [first, second]
        )
        for query in ("100%_", "{name}", "ЄВРОПА"):
            self.assertEqual(self.references(await self.command("/search", [query])), [first])
        self.assertEqual(self.references(await self.command("/search", ["STRASSE"])), [second])
        self.assertEqual(self.references(await self.command("/search", ["%' OR 1=1 --"])), [])

    async def test_search_keyset_pagination_and_literal_braces_footer(self) -> None:
        expected = [await self.seed("{name} " + str(index)) for index in range(25)]
        found: list[int] = []
        args = ["{name}"]
        while True:
            result = await self.command("/search", args)
            assert isinstance(result, str)
            found.extend(self.references(result))
            cursor = self.cursor(result)
            if cursor is None:
                break
            self.assertIn("{name}", result)
            args = ["after", str(cursor), "{name}"]
        self.assertEqual(found, expected)

    async def test_no_match_window_provides_progress_cursor_and_finds_later_match(self) -> None:
        for index in range(4):
            await self.seed("other " + str(index))
        expected = await self.seed("needle")
        with patch("histoire.archive.SEARCH_WINDOW_SIZE", 2):
            args = ["needle"]
            seen: list[int] = []
            cursors: list[int] = []
            for _ in range(3):
                result = await self.command("/search", args)
                assert isinstance(result, str)
                seen.extend(self.references(result))
                cursor = self.cursor(result)
                if cursor is None:
                    break
                cursors.append(cursor)
                args = ["after", str(cursor), "needle"]
        self.assertEqual(cursors, [2, 4])
        self.assertEqual(seen, [expected])

    async def test_output_utf16_bound_does_not_skip_undisplayed_matches(self) -> None:
        query = "🔎" * 128
        expected = [
            await self.seed(query + "😀" * 500, chat=9_000_000_000_000_000_000, label="😀" * 100)
            for _ in range(15)
        ]
        found: list[int] = []
        args = [query]
        while True:
            result = await self.command("/search", args)
            assert isinstance(result, str)
            self.assertLessEqual(len(result.encode("utf-16-le")) // 2, 3500)
            found.extend(self.references(result))
            cursor = self.cursor(result)
            if cursor is None:
                break
            args = ["after", str(cursor), query]
        self.assertEqual(found, expected)

    async def test_history_composite_identity_and_source_time_order(self) -> None:
        edit = await self.seed("EDIT", message=7, source=NOW + 10)
        original = await self.seed("ORIGINAL", message=7, source=NOW)
        await self.seed("OTHER_CHAT", chat=11, message=7)
        await self.seed("OTHER_CONNECTION", connection="b", message=7)
        await self.seed("OTHER_MESSAGE", message=8)
        result = await self.command("/history", [str(edit)])
        self.assertEqual(self.references(result), [original, edit])
        assert isinstance(result, str)
        self.assertNotIn("OTHER_", result)
        self.assertEqual(
            await self.command("/history", [str(edit), "after", str(original + 1)]),
            "Неверный курсор истории.",
        )

    async def test_history_paginates_by_source_time_and_revision_tiebreaker(self) -> None:
        references = [
            await self.seed(str(index), message=7, source=NOW + 20 - index) for index in range(15)
        ]
        found: list[int] = []
        args = [str(references[0])]
        while True:
            result = await self.command("/history", args)
            assert isinstance(result, str)
            found.extend(self.references(result))
            cursor = self.cursor(result, "history")
            if cursor is None:
                break
            args = [str(references[0]), "after", str(cursor)]
        self.assertEqual(found, list(reversed(references)))

    async def test_scope_owner_enabled_pause_self_and_purge_policy(self) -> None:
        allowed = await self.seed("VISIBLE", chat=10)
        hidden = {}
        for index, reason in enumerate(("foreign", "disabled", "paused", "purge", "self"), 11):
            hidden[reason] = await self.seed(
                "HIDDEN_" + reason, connection=reason, chat=2 if reason == "self" else index
            )
        await self.sql("UPDATE connections SET owner_id=99 WHERE connection_id='foreign'")
        await self.sql("UPDATE connections SET enabled=0 WHERE connection_id='disabled'")
        await self.sql("UPDATE chats SET paused=1 WHERE connection_id='paused'")
        await self.sql(
            "INSERT INTO purge_operations(id,connection_id,chat_id,phase,created_at) "
            "SELECT 'operation',connection_id,chat_id,'cleaning',? FROM chats "
            "WHERE connection_id='purge'",
            (NOW,),
        )
        result = await self.command("/export")
        assert isinstance(result, ArchiveDocument)
        self.assertEqual(
            [json.loads(line)["revision_id"] for line in result.data.splitlines()], [allowed]
        )
        self.assertEqual(self.references(await self.command("/search", ["HIDDEN"])), [])
        for reference in hidden.values():
            self.assertEqual(await self.command("/history", [str(reference)]), "Версия недоступна.")

    async def test_global_pause_and_purge_deny_all_content(self) -> None:
        reference = await self.seed("PRIVATE_CONTENT")
        await self.sql("UPDATE capture_policy SET paused=1")
        for command, args in (
            ("/search", ["PRIVATE"]),
            ("/history", [str(reference)]),
            ("/export", []),
        ):
            result = await self.command(command, args)
            self.assertIsInstance(result, str)
            self.assertNotIn("PRIVATE_CONTENT", str(result))
        await self.sql("UPDATE capture_policy SET paused=0")
        await self.sql(
            "INSERT INTO purge_operations(id,phase,created_at) VALUES('global','draining',?)",
            (NOW,),
        )
        result = await self.command("/export")
        self.assertIsInstance(result, str)
        self.assertNotIn("PRIVATE_CONTENT", str(result))

    async def test_expired_rows_hidden_before_maintenance_and_forever_restores_visibility(
        self,
    ) -> None:
        expired = await self.seed("EXPIRED", created=NOW - 86401)
        live = await self.seed("LIVE")
        await self.sql("UPDATE settings SET retention_days=1")
        self.assertEqual(self.references(await self.command("/search", ["EXPIRED"])), [])
        self.assertEqual(await self.command("/history", [str(expired)]), "Версия недоступна.")
        page = await self.command("/export")
        assert isinstance(page, ArchiveDocument)
        self.assertEqual(
            [json.loads(line)["revision_id"] for line in page.data.splitlines()], [live]
        )
        await self.sql("UPDATE settings SET retention_days=0")
        self.assertEqual(self.references(await self.command("/search", ["EXPIRED"])), [expired])

    async def test_export_jsonl_pages_include_full_content_without_private_file_metadata(
        self,
    ) -> None:
        expected = [
            await self.seed("Текст\n" + str(index), caption="Підпис") for index in range(105)
        ]
        await self.sql("UPDATE messages SET deleted_at=? WHERE message_id=1", (NOW + 1,))
        await self.sql(
            "INSERT INTO media(revision_id,attachment_index,connection_id,chat_id,"
            "message_id,generation,kind,file_id,file_unique_id,original_name,relative_path,"
            "expected_size,actual_size,state,next_attempt_at) "
            "VALUES(?,0,'a',10,1,0,'video_note','PRIVATE_FILE_ID','PRIVATE_UNIQUE',"
            "'PRIVATE_FILENAME','media/PRIVATE_PATH',8,8,'ready',0)",
            (expected[0],),
        )
        first = await self.command("/export")
        assert isinstance(first, ArchiveDocument)
        self.assertEqual(len(first.data.splitlines()), 100)
        self.assertEqual(first.next_cursor, expected[99])
        self.assertIn("Файлы медиа не включены", first.caption)
        for private in (
            b"PRIVATE_FILE_ID",
            b"PRIVATE_UNIQUE",
            b"PRIVATE_FILENAME",
            b"PRIVATE_PATH",
        ):
            self.assertNotIn(private, first.data)
        record = json.loads(first.data.splitlines()[0])
        self.assertEqual(record["text"], "Текст\n0")
        self.assertEqual(record["caption"], "Підпис")
        self.assertEqual(record["deleted_at"], NOW + 1)
        self.assertEqual(
            record["media"],
            [{"kind": "video_note", "state": "ready", "expected_size": 8, "actual_size": 8}],
        )
        second = await self.command("/export", ["after", str(first.next_cursor)])
        assert isinstance(second, ArchiveDocument)
        self.assertIsNone(second.next_cursor)
        found = [
            json.loads(line)["revision_id"] for line in (first.data + second.data).splitlines()
        ]
        self.assertEqual(found, expected)

    async def test_export_byte_limit_continues_without_truncating_rows(self) -> None:
        expected = [await self.seed("ж" * 120_000) for _ in range(8)]
        found: list[int] = []
        args: list[str] = []
        for _ in range(10):
            page = await self.command("/export", args)
            assert isinstance(page, ArchiveDocument)
            self.assertLessEqual(len(page.data), 1024**2)
            records = [json.loads(line) for line in page.data.splitlines()]
            self.assertTrue(all(record["text"] == "ж" * 120_000 for record in records))
            found.extend(record["revision_id"] for record in records)
            if page.next_cursor is None:
                break
            args = ["after", str(page.next_cursor)]
        self.assertEqual(found, expected)

    async def test_oversized_single_export_row_is_explicit_and_not_skipped(self) -> None:
        await self.seed("ж" * 600_000)
        response = await self.command("/export")
        self.assertIsInstance(response, str)
        self.assertIn("не были усечены", str(response))

    async def test_read_only_and_invalid_arguments(self) -> None:
        await self.seed()
        before = await self.store.call(lambda: self.store.db.total_changes)
        for command, args in (
            ("/search", []),
            ("/search", ["after", "-1", "x"]),
            ("/history", ["0"]),
            ("/history", ["1", "after", str(2**64)]),
            ("/export", ["after", "invalid"]),
            ("/unknown", []),
        ):
            self.assertIsInstance(await self.command(command, args), str)
        self.assertEqual(await self.store.call(lambda: self.store.db.total_changes), before)

    async def test_progress_budget_clears_handler_and_preserves_owner_receipt_transaction(
        self,
    ) -> None:
        for _ in range(200):
            await self.seed("not matching")
        event = ControlEvent(1000, 1, 1, "private", text="/search missing")
        with patch("histoire.archive.SQL_PROGRESS_CALLS", 0):
            result = await self.store.call(
                self.store.apply,
                event,
                NOW,
                lambda store, event, now: archive_command(store, "/search", ["missing"], now),
            )
        self.assertIn("Запрос слишком большой", result.command_result)
        self.assertFalse(await self.store.call(lambda: self.store.db.in_transaction))
        self.assertEqual(
            await self.store.call(
                lambda: self.store.db.execute(
                    "SELECT COUNT(*) FROM receipts WHERE update_id=1000"
                ).fetchone()[0]
            ),
            1,
        )
        self.assertTrue(self.references(await self.command("/search", ["not"])))
