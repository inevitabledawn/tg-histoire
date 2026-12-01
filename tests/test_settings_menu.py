# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
from dataclasses import replace

import pytest

from histoire.commands import handle_command
from histoire.events import ControlEvent
from histoire.storage import Storage


def test_settings_has_buttons_and_owner_scoped_callbacks(tmp_path):
    async def scenario():
        async with Storage(tmp_path / "archive.db", 11, 2) as store:
            result = await store.call(
                store.apply,
                ControlEvent(1, 11, 11, "private", "/settings"),
                100,
                command=handle_command,
            )
            menu = result.command_result
            assert hasattr(menu, "rows"), "settings must provide an interactive keyboard"
            assert len(menu.rows) == 4
            for row in menu.rows:
                for label, data in row:
                    assert label and data.startswith("settings:11:") and len(data.encode()) <= 64

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "section,value,column,expected",
    [
        ("notifications", "off", "notification_mode", "off"),
        ("notifications", "full_text", "notification_mode", "full_text"),
        ("media", "on", "media_enabled", 1),
        ("own_deletions", "off", "notify_own_deletions", 0),
        ("retention", "3650", "retention_days", 3650),
        ("retention", "forever", "retention_days", 0),
    ],
)
def test_menu_actions_change_only_the_current_owner_and_are_idempotent(
    tmp_path, section, value, column, expected
):
    async def scenario():
        async with (
            Storage(tmp_path / "a.db", 11, 2) as store,
            Storage(tmp_path / "b.db", 22, 2) as other,
        ):
            event = ControlEvent(
                1,
                11,
                11,
                "private",
                callback_data=f"settings:11:set:{section}:{value}",
                callback_id="cb1",
                source_message_id=9,
            )
            result = await store.call(store.apply, event, 100, command=handle_command)
            assert hasattr(result.command_result, "rows")
            assert (
                await store.call(
                    lambda: store.db.execute(f"SELECT {column} FROM settings").fetchone()[0]
                )
                == expected
            )
            assert (
                await store.call(store.apply, event, 101, command=handle_command)
            ).outcome == "duplicate"
            assert (
                await other.call(other.apply, event, 101, command=handle_command)
            ).outcome == "ignored"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "changes",
    [
        {"sender_id": 22},
        {"chat_id": 22},
        {"chat_type": "group"},
        {"business_connection_id": "foreign"},
        {"chat_id": None},
        {"source_message_id": None},
        {"callback_id": None},
        {"callback_data": "settings:22:set:media:on"},
        {"callback_data": "settings:11:set:retention:3651"},
        {"callback_data": "settings:11:set:retention:-1"},
        {"callback_data": "settings:11:set:owner_id:22"},
        {"callback_data": "settings:11:set:media:on:extra"},
        {"callback_data": "settings:11:set:media:" + "x" * 100},
    ],
)
def test_rejects_forged_or_cross_account_callbacks_without_settings_changes(tmp_path, changes):
    async def scenario():
        async with Storage(tmp_path / "archive.db", 11, 2) as store:
            before = await store.call(
                lambda: tuple(store.db.execute("SELECT * FROM settings").fetchone())
            )
            event = replace(
                ControlEvent(
                    1,
                    11,
                    11,
                    "private",
                    callback_data="settings:11:set:media:on",
                    callback_id="cb1",
                    source_message_id=9,
                ),
                **changes,
            )
            await store.call(store.apply, event, 100, command=handle_command)
            after = await store.call(
                lambda: tuple(store.db.execute("SELECT * FROM settings").fetchone())
            )
            assert after == before

    asyncio.run(scenario())


def test_retention_selection_requires_confirmation(tmp_path):
    async def scenario():
        async with Storage(tmp_path / "archive.db", 11, 2) as store:
            event = ControlEvent(
                1,
                11,
                11,
                "private",
                callback_data="settings:11:confirm:retention:1",
                callback_id="cb1",
                source_message_id=9,
            )
            result = await store.call(store.apply, event, 100, command=handle_command)
            assert hasattr(result.command_result, "rows")
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT retention_days FROM settings").fetchone()[0]
                )
                == 30
            )
            assert any(
                data == "settings:11:set:retention:1"
                for row in result.command_result.rows
                for _, data in row
            )

    asyncio.run(scenario())


def test_runtime_delivers_keyboard_edits_in_place_and_acknowledges(tmp_path):
    from unittest.mock import AsyncMock, patch

    from histoire.config import Config
    from histoire.runtime import account_runtime
    from histoire.telegram import AiogramTransport

    async def scenario():
        transport = AiogramTransport("123456:TEST_TOKEN")
        with (
            patch.object(transport.bot, "send_message", new=AsyncMock()) as send,
            patch.object(transport.bot, "edit_message_text", new=AsyncMock()) as edit,
            patch.object(transport.bot, "answer_callback_query", new=AsyncMock()) as ack,
        ):
            async with account_runtime(
                Config(tmp_path / "unused", 11, tmp_path / "data"), transport, 123456
            ) as account:
                await account.apply(ControlEvent(1, 11, 11, "private", "/settings"), 100)
                assert send.await_count == 1
                assert send.call_args.kwargs.get("reply_markup") is not None
                callback = ControlEvent(
                    2,
                    11,
                    11,
                    "private",
                    callback_data="settings:11:set:media:on",
                    callback_id="cb2",
                    source_message_id=9,
                )
                await account.apply(callback, 101)
                assert edit.call_args.kwargs["chat_id"] == 11
                assert edit.call_args.kwargs["message_id"] == 9
                assert ack.await_count == 1
                assert send.await_count == 1
                await account.apply(
                    replace(callback, update_id=3, sender_id=22, callback_id="attack"), 102
                )
                assert edit.await_count == 1 and ack.await_count == 1
        await transport.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "section", ["notifications", "media", "own_deletions", "retention", "home"]
)
def test_menu_navigation_is_read_only_and_buttons_are_bounded(tmp_path, section):
    async def scenario():
        async with Storage(tmp_path / "archive.db", 11, 2) as store:
            before = await store.call(
                lambda: tuple(store.db.execute("SELECT * FROM settings").fetchone())
            )
            result = await store.call(
                store.apply,
                ControlEvent(
                    1,
                    11,
                    11,
                    "private",
                    callback_data=f"settings:11:view:{section}",
                    callback_id="cb1",
                    source_message_id=9,
                ),
                100,
                command=handle_command,
            )
            assert result.command_result.rows
            assert all(
                1 <= len(data.encode()) <= 64
                for row in result.command_result.rows
                for _, data in row
            )
            assert (
                await store.call(
                    lambda: tuple(store.db.execute("SELECT * FROM settings").fetchone())
                )
                == before
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "error_text,expected_new_messages",
    [("Bad Request: message is not modified", 0), ("Bad Request: message to edit not found", 1)],
)
def test_menu_delivery_handles_unchanged_and_deleted_messages(error_text, expected_new_messages):
    from unittest.mock import AsyncMock, patch

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageText

    from histoire.settings_menu import SettingsMenu
    from histoire.telegram import AiogramTransport

    async def scenario():
        transport = AiogramTransport("123456:TEST_TOKEN")
        failure = TelegramBadRequest(method=EditMessageText(text="test"), message=error_text)
        with (
            patch.object(transport.bot, "edit_message_text", new=AsyncMock(side_effect=failure)),
            patch.object(transport.bot, "send_message", new=AsyncMock()) as send,
        ):
            await transport.send_settings(
                11, SettingsMenu("test", ((("Settings", "settings:11:view:home"),),)), 9
            )
            assert send.await_count == expected_new_messages
            if expected_new_messages:
                assert send.call_args.kwargs["chat_id"] == 11
                assert (
                    send.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
                    == "settings:11:view:home"
                )
        await transport.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "days,forbidden,expected",
    [
        (1, ("−1 дн.", "−30 дн."), ("+1 дн.", "settings:11:confirm:retention:2")),
        (3650, ("+1 дн.", "+30 дн."), ("−30 дн.", "settings:11:confirm:retention:3620")),
    ],
)
def test_retention_adjustment_buttons_stay_in_range(tmp_path, days, forbidden, expected):
    from histoire.settings_menu import settings_menu

    async def scenario():
        async with Storage(tmp_path / "archive.db", 11, 2) as store:
            await store.call(
                store.transaction, lambda db: store.update_settings(retention_days=days)
            )
            menu = await store.call(settings_menu, store, "retention")
            buttons = [button for row in menu.rows for button in row]
            assert expected in buttons
            assert not any(label in forbidden for label, _ in buttons)

    asyncio.run(scenario())
