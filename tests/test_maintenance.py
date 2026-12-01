# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
from pathlib import Path

from histoire.commands import handle_command
from histoire.events import ControlEvent, MessageEvent
from histoire.maintenance import (
    cleanup_files,
    confirm_purge,
    purge_batch,
    request_purge,
    retention_batch,
)
from histoire.storage import Storage


def test_purge_nonce_restart_boundary(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = await Storage(tmp_path / "archive.db", 1, 2).open()
        await store.call(store.verify_connection, "c", 1, True, 100)
        await store.call(store.apply, MessageEvent(1, "c", 3, 1, 100, 100, text="unselected"), 100)
        await store.call(store.transaction, lambda db: store.select_chat("c", 3, 100))
        await store.call(store.apply, MessageEvent(2, "c", 3, 2, 101, 101, text="private"), 101)
        nonce = await store.call(store.transaction, lambda db: request_purge(db, 1, 102, "c", 3))
        assert (
            await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 9, 103)) is None
        )
        assert await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 103))
        assert (
            await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 103)) is None
        )
        await store.close()
        store = await Storage(tmp_path / "archive.db", 1, 2).open()
        for _ in range(3):
            await store.call(store.transaction, purge_batch)
            await store.call(store.transaction, lambda db: cleanup_files(db, tmp_path, 104))
        assert (
            await store.call(
                lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            )
            == 0
        )
        await store.call(store.transaction, lambda db: store.resume_chat("c", 3, 105))
        result = await store.call(
            store.apply, MessageEvent(3, "c", 3, 2, 101, 106, edited=True, text="old secret"), 106
        )
        assert result.outcome == "ignored"
        await store.close()

    asyncio.run(scenario())


def test_commands_access_and_expiry(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            for event in [
                ControlEvent(1, 9, 1, "private", text="/start"),
                ControlEvent(2, 1, 9, "private", text="/start"),
                ControlEvent(3, 1, 1, "group", text="/start"),
                ControlEvent(4, 1, 1, "private", text="/start", business_connection_id="c"),
            ]:
                result = await store.call(store.apply, event, 100, command=handle_command)
                assert result.outcome == "ignored"
            result = await store.call(
                store.apply,
                ControlEvent(5, 1, 1, "private", text="/start"),
                100,
                command=handle_command,
            )
            assert "l’histoire" in result.command_result
            nonce = await store.call(store.transaction, lambda db: request_purge(db, 1, 100))
            assert (
                await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 400))
                is None
            )
            assert await store.call(store.transaction, lambda db: retention_batch(db, 100)) == 0

    asyncio.run(scenario())


def test_purge_waits_for_prior_retention_file_cleanup(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(store.apply, MessageEvent(1, "c", 3, 1, 100, 100), 100)
            await store.call(store.transaction, lambda db: store.select_chat("c", 3, 100))
            await store.call(
                store.transaction,
                lambda db: db.execute(
                    "INSERT INTO file_cleanup(path,connection_id,chat_id,state,next_attempt_at) "
                    "VALUES('media/abc','c',3,'pending',999999)"
                ),
            )
            nonce = await store.call(
                store.transaction, lambda db: request_purge(db, 1, 101, "c", 3)
            )
            op = await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 102))
            await store.call(store.transaction, purge_batch)
            phase = await store.call(
                lambda: store.db.execute(
                    "SELECT phase FROM purge_operations WHERE id=?", (op,)
                ).fetchone()[0]
            )
            assert phase == "cleaning"
            await store.call(store.transaction, lambda db: cleanup_files(db, tmp_path, 999999))
            await store.call(store.transaction, purge_batch)
            assert (
                await store.call(
                    lambda: store.db.execute(
                        "SELECT phase FROM purge_operations WHERE id=?", (op,)
                    ).fetchone()[0]
                )
                == "complete"
            )

    asyncio.run(scenario())


def test_huge_chat_id_does_not_stop_ingestion(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            for index, text in enumerate(["/chats select c " + "9" * 100, "/purge c " + "9" * 100]):
                result = await store.call(
                    store.apply,
                    ControlEvent(index, 1, 1, "private", text=text),
                    100,
                    command=handle_command,
                )
                assert result.outcome == "applied"
                assert result.command_result
            result = await store.call(
                store.apply,
                ControlEvent(3, 1, 1, "private", text="/purge all"),
                100,
                command=handle_command,
            )
            assert "весь локальный архив" in result.command_result

    asyncio.run(scenario())


def test_all_purge_persists_global_pause_for_new_chats_until_resume(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = await Storage(tmp_path / "archive.db", 1, 2).open()
        await store.call(store.verify_connection, "c", 1, True, 100)
        await store.call(lambda: store.db.execute("UPDATE capture_policy SET capture_since=100"))
        await store.call(store.apply, MessageEvent(1, "c", 10, 7, 101, 101), 101)
        nonce = await store.call(store.transaction, lambda db: request_purge(db, 1, 102))
        await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 103))
        assert (
            await store.call(
                lambda: store.db.execute("SELECT paused FROM capture_policy").fetchone()[0]
            )
            == 1
        )
        await store.close()
        store = await Storage(tmp_path / "archive.db", 1, 2).open()
        try:
            result = await store.call(store.apply, MessageEvent(2, "c", 11, 8, 104, 104), 104)
            assert result.outcome == "ignored"
            for _ in range(3):
                await store.call(store.transaction, purge_batch)
            result = await store.call(store.apply, MessageEvent(3, "c", 12, 9, 105, 105), 105)
            assert result.outcome == "ignored"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                )
                == 0
            )
            await store.call(store.transaction, lambda db: store.resume_all(200))
            result = await store.call(
                store.apply, MessageEvent(4, "c", 13, 10, 199, 201, edited=True), 201
            )
            assert result.outcome == "ignored"
            result = await store.call(store.apply, MessageEvent(5, "c", 13, 11, 201, 201), 202)
            assert result.outcome == "applied"
        finally:
            await store.close()

    asyncio.run(scenario())


def test_single_purge_keeps_scope_paused_and_allows_other_new_chats(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(
                lambda: store.db.execute("UPDATE capture_policy SET capture_since=100")
            )
            await store.call(store.apply, MessageEvent(1, "c", 10, 7, 101, 101), 101)
            nonce = await store.call(
                store.transaction, lambda db: request_purge(db, 1, 102, "c", 10)
            )
            await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 103))
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT paused FROM capture_policy").fetchone()[0]
                )
                == 0
            )
            result = await store.call(store.apply, MessageEvent(2, "c", 11, 8, 104, 104), 104)
            assert result.outcome == "applied"
            for _ in range(3):
                await store.call(store.transaction, purge_batch)
            result = await store.call(store.apply, MessageEvent(3, "c", 10, 9, 105, 105), 105)
            assert result.outcome == "ignored"
            assert (
                await store.call(
                    lambda: store.db.execute(
                        "SELECT paused FROM chats WHERE chat_id=10"
                    ).fetchone()[0]
                )
                == 1
            )

    asyncio.run(scenario())


def test_retention_and_purge_preserve_explicit_unselected_pause(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(
                store.transaction,
                lambda db: db.execute(
                    "INSERT INTO chats(connection_id,chat_id,observed_at,paused) "
                    "VALUES('c',10,100,1)"
                ),
            )
            await store.call(store.transaction, lambda db: retention_batch(db, 100000))
            assert (
                await store.call(lambda: store.db.execute("SELECT paused FROM chats").fetchone()[0])
                == 1
            )
            nonce = await store.call(store.transaction, lambda db: request_purge(db, 1, 100001))
            await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 100002))
            await store.call(store.transaction, purge_batch)
            assert (
                await store.call(lambda: store.db.execute("SELECT paused FROM chats").fetchone()[0])
                == 1
            )

    asyncio.run(scenario())


def test_resume_all_requires_owner_control_and_completed_purge(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            nonce = await store.call(store.transaction, lambda db: request_purge(db, 1, 100))
            await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 101))

            async def paused() -> int:
                return await store.call(
                    lambda: store.db.execute("SELECT paused FROM capture_policy").fetchone()[0]
                )

            for event in (
                ControlEvent(1, 9, 1, "private", text="/chats resume all"),
                ControlEvent(2, 1, 9, "private", text="/chats resume all"),
            ):
                result = await store.call(store.apply, event, 102, command=handle_command)
                assert result.outcome == "ignored"
                assert await paused() == 1
            # Even the owner cannot cross an incomplete cleanup barrier.
            await store.call(
                store.apply,
                ControlEvent(3, 1, 1, "private", text="/chats resume all"),
                103,
                command=handle_command,
            )
            assert await paused() == 1
            await store.call(store.transaction, purge_batch)
            await store.call(
                store.apply,
                ControlEvent(4, 1, 1, "private", text="/chats resume all"),
                104,
                command=handle_command,
            )
            assert await paused() == 0

    asyncio.run(scenario())


def test_same_second_resume_cannot_reconstruct_purged_content(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(
                lambda: store.db.execute("UPDATE capture_policy SET capture_since=100")
            )
            await store.call(
                store.apply, MessageEvent(1, "c", 10, 7, 101, 101, text="original"), 101
            )
            nonce = await store.call(
                store.transaction, lambda db: request_purge(db, 1, 101, "c", 10)
            )
            await store.call(store.transaction, lambda db: confirm_purge(db, nonce, 1, 101))
            for _ in range(2):
                await store.call(store.transaction, purge_batch)
            await store.call(store.transaction, lambda db: store.resume_chat("c", 10, 101))
            result = await store.call(
                store.apply, MessageEvent(2, "c", 10, 7, 101, 102, edited=True, text="erased"), 102
            )
            assert result.outcome == "ignored"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                )
                == 0
            )
            result = await store.call(store.apply, MessageEvent(3, "c", 10, 8, 102, 102), 103)
            assert result.outcome == "applied"

    asyncio.run(scenario())


def test_retention_cleanup_cannot_be_reversed_by_later_edits(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "archive.db"
        store = await Storage(path, 1, 2, default_retention_days=1).open()
        try:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(
                lambda: store.db.execute("UPDATE capture_policy SET capture_since=100")
            )
            await store.call(
                store.apply, MessageEvent(1, "c", 10, 7, 101, 101, text="synthetic"), 101
            )
            assert await store.call(store.transaction, lambda db: retention_batch(db, 86502)) == 1
            for days, update in ((3, 2), (0, 3)):
                await store.call(
                    store.transaction,
                    lambda db, days=days: store.update_settings(retention_days=days),
                )
                result = await store.call(
                    store.apply,
                    MessageEvent(
                        update, "c", 10, 7, 101, 86503, edited=True, text="synthetic edit"
                    ),
                    86503,
                )
                assert result.reason == "outside_capture_window"
            assert await store.call(
                lambda: store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            ) == 0
        finally:
            await store.close()

        async with Storage(path, 1, 2) as store:
            old = await store.call(
                store.apply,
                MessageEvent(4, "c", 10, 7, 101, 86504, edited=True, text="late edit"),
                86504,
            )
            assert old.reason == "outside_capture_window"
            fresh = await store.call(
                store.apply, MessageEvent(5, "c", 10, 8, 102, 102, text="new"), 86504
            )
            assert fresh.outcome == "applied"
            assert await store.call(
                lambda: store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            ) == 1

    asyncio.run(scenario())


def test_unlimited_retention_preserves_archive_and_runs_administrative_cleanup(
    tmp_path: Path,
) -> None:
    from histoire.events import DeletionEvent, MediaAttachment

    async def scenario() -> None:
        async with Storage(
            tmp_path / "archive.db", 1, 2, default_retention_days=0, default_media_enabled=True
        ) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(
                lambda: store.db.execute("UPDATE capture_policy SET capture_since=100")
            )
            await store.call(
                store.apply,
                MessageEvent(
                    1,
                    "c",
                    10,
                    7,
                    101,
                    101,
                    text="old text",
                    media=(MediaAttachment("document", "file", expected_size=1),),
                ),
                101,
            )
            await store.call(store.apply, DeletionEvent(2, "c", 12, (8,)), 105)
            await store.call(
                store.transaction,
                lambda db: (
                    db.execute(
                        "UPDATE media SET state='ready',relative_path='media/abc',actual_size=1"
                    ),
                    db.execute(
                        "INSERT INTO file_cleanup(path,state,next_attempt_at) "
                        "VALUES('media/def','done',0)"
                    ),
                    db.execute(
                        "INSERT INTO chats(connection_id,chat_id,observed_at) VALUES('c',11,100)"
                    ),
                ),
            )
            assert (
                await store.call(store.transaction, lambda db: retention_batch(db, 100000000)) == 0
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                )
                == 2
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
                )
                == 1
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM media").fetchone()[0]
                )
                == 1
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
                )
                == 0
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM file_cleanup").fetchone()[0]
                )
                == 0
            )
            assert (
                await store.call(
                    lambda: store.db.execute(
                        "SELECT COUNT(*) FROM chats WHERE chat_id=11"
                    ).fetchone()[0]
                )
                == 0
            )
            await store.call(store.transaction, lambda db: store.update_settings(retention_days=1))
            assert (
                await store.call(store.transaction, lambda db: retention_batch(db, 100000000)) == 2
            )
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                )
                == 0
            )
            assert await store.call(
                lambda: tuple(store.db.execute("SELECT path,state FROM file_cleanup").fetchone())
            ) == ("media/abc", "pending")

    asyncio.run(scenario())
