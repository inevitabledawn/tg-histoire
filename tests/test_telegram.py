# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import os
import sqlite3
from collections import deque
from collections.abc import Awaitable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramConflictError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.methods import GetUpdates
from aiogram.types import BufferedInputFile, Update, WebhookInfo

from histoire.access import ConnectionCache, ConnectionInfo, ConnectionUnavailable, is_owner_control
from histoire.events import (
    ConnectionEvent,
    ControlEvent,
    DeletionEvent,
    Event,
    IgnoredEvent,
    MessageEvent,
)
from histoire.storage import Storage
from histoire.telegram import (
    ALLOWED_UPDATES,
    IDLE_RESET_SECONDS,
    AiogramTransport,
    MalformedUpdate,
    PollEngine,
    PollingConflict,
    TelegramFailure,
    TransientTelegramError,
    normalize_update,
)

NOW = 1_800_000_000
OWNER = 123


def run[T](coroutine: Awaitable[T]) -> T:
    async def execute() -> T:
        return await coroutine

    return asyncio.run(execute())


def business_update(update_id: int = 1, *, edited: bool = False, **changes: Any) -> Update:
    message = {
        "message_id": 3,
        "date": NOW - 10,
        "business_connection_id": "connection",
        "chat": {"id": 456, "type": "private"},
        "text": "PRIVATE_SECRET",
        **changes,
    }
    return Update.model_validate(
        {
            "update_id": update_id,
            "edited_business_message" if edited else "business_message": message,
        }
    )


def control_update(update_id: int = 1, **changes: Any) -> Update:
    return Update.model_validate(
        {
            "update_id": update_id,
            "message": {
                "message_id": 3,
                "date": NOW,
                "from": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                "chat": {"id": OWNER, "type": "private"},
                "text": "/start",
                **changes,
            },
        }
    )


class FakeTransport:
    def __init__(self, batches: list[list[Update] | Exception] | None = None) -> None:
        self.batches = deque(batches or [])
        self.offsets: list[int | None] = []
        self.lookups: list[str] = []
        self.info = ConnectionInfo("connection", OWNER, True, NOW)
        self.lookup_errors: deque[Exception] = deque()

    async def get_updates(self, offset: int | None) -> list[Update]:
        self.offsets.append(offset)
        result = self.batches.popleft() if self.batches else []
        if isinstance(result, Exception):
            raise result
        return result

    async def get_business_connection(self, connection_id: str) -> ConnectionInfo:
        self.lookups.append(connection_id)
        if self.lookup_errors:
            raise self.lookup_errors.popleft()
        return self.info


def test_message_and_edit_normalization_without_nested_content() -> None:
    original = normalize_update(
        business_update(
            reply_to_message={
                "message_id": 2,
                "date": NOW - 11,
                "chat": {"id": 456, "type": "private"},
                "text": "NESTED_SECRET",
            }
        )
    )
    assert isinstance(original, MessageEvent)
    assert original.text == "PRIVATE_SECRET"
    assert original.created_at == NOW - 10
    assert "NESTED_SECRET" not in str(original)
    assert not hasattr(original, "reply_to_message")
    edited = normalize_update(business_update(edited=True, edit_date=NOW))
    assert isinstance(edited, MessageEvent)
    assert edited.edited and edited.source_at == NOW
    with pytest.raises(MalformedUpdate):
        normalize_update(business_update(edited=True))


def test_view_once_original_is_captured_from_reply() -> None:
    event = normalize_update(
        business_update(
            reply_to_message={
                "message_id": 2,
                "date": NOW - 11,
                "chat": {"id": 456, "type": "private"},
                "from": {"id": 99, "is_bot": False, "first_name": "Peer"},
                "caption": "NESTED_SECRET",
                "photo": [{"file_id": "hidden", "file_unique_id": "u9", "width": 1, "height": 1}],
            }
        )
    )
    assert isinstance(event, MessageEvent)
    assert event.media == () and event.capture is not None
    assert event.capture.message_id == 2
    assert event.capture.created_at == NOW - 11
    assert event.capture.media[0].file_id == "hidden"
    assert event.capture.caption == "NESTED_SECRET"
    assert event.capture.sender_id == 99
    assert "hidden" not in repr(event.capture)


def test_media_selects_one_photo_and_preserves_untrusted_name_as_metadata() -> None:
    event = normalize_update(
        business_update(
            photo=[
                {"file_id": "small", "file_unique_id": "u1", "width": 20, "height": 20},
                {"file_id": "large", "file_unique_id": "u2", "width": 100, "height": 100},
            ]
        )
    )
    assert isinstance(event, MessageEvent)
    assert len(event.media) == 1 and event.media[0].file_id == "large"
    event = normalize_update(
        business_update(
            document={
                "file_id": "file",
                "file_unique_id": "unique",
                "file_name": "../../PRIVATE_SECRET",
                "mime_type": "application/octet-stream",
                "file_size": 12,
            }
        )
    )
    assert isinstance(event, MessageEvent)
    assert event.media[0].original_name == "../../PRIVATE_SECRET"
    assert event.media[0].expected_size == 12
    assert "PRIVATE_SECRET" not in repr(event.media[0])


def test_video_note_normalization_and_ephemeral_exclusion() -> None:
    note = {
        "file_id": "PRIVATE_FILE",
        "file_unique_id": "unique",
        "length": 240,
        "duration": 12,
        "file_size": 456,
    }
    event = normalize_update(business_update(video_note=note))
    assert isinstance(event, MessageEvent)
    assert len(event.media) == 1 and event.media[0].kind == "video_note"
    assert event.media[0].file_id == "PRIVATE_FILE" and event.media[0].expected_size == 456
    assert event.media[0].mime_type is None and event.media[0].original_name is None
    assert isinstance(
        normalize_update(business_update(video_note=note, ephemeral_message_id=9)), IgnoredEvent
    )


def test_ephemeral_and_unsupported_media_are_not_downloaded() -> None:
    assert isinstance(normalize_update(business_update(ephemeral_message_id=5)), IgnoredEvent)
    event = normalize_update(business_update(location={"latitude": 1, "longitude": 2}))
    assert isinstance(event, MessageEvent) and not event.media
    photo = {"file_id": "photo", "file_unique_id": "u", "width": 20, "height": 20}
    update = business_update(photo=[photo])
    assert update.business_message is not None
    update = update.model_copy(
        update={
            "business_message": update.business_message.model_copy(update={"live_photo": object()})
        }
    )
    event = normalize_update(update)
    assert isinstance(event, MessageEvent) and not event.media


def test_deletion_and_connection_normalization() -> None:
    deletion = {
        "business_connection_id": "connection",
        "chat": {"id": 456, "type": "private"},
        "message_ids": [1, 2],
    }
    event = normalize_update(
        Update.model_validate(
            {
                "update_id": 3,
                "deleted_business_messages": deletion,
            }
        )
    )
    assert isinstance(event, DeletionEvent) and event.message_ids == (1, 2)
    deletion["chat"] = {"id": -10, "type": "group"}
    assert isinstance(
        normalize_update(
            Update.model_validate(
                {
                    "update_id": 3,
                    "deleted_business_messages": deletion,
                }
            )
        ),
        IgnoredEvent,
    )
    event = normalize_update(
        Update.model_validate(
            {
                "update_id": 4,
                "business_connection": {
                    "id": "connection",
                    "user": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                    "user_chat_id": OWNER,
                    "date": NOW - 100,
                    "is_enabled": False,
                },
            }
        ),
        now=NOW,
    )
    assert isinstance(event, ConnectionEvent)
    assert not event.enabled and event.checked_at == NOW


@pytest.mark.parametrize(
    ("sender", "chat", "kind", "business", "accepted"),
    [
        (OWNER, OWNER, "private", None, True),
        (999, OWNER, "private", None, False),
        (OWNER, 999, "private", None, False),
        (OWNER, OWNER, "group", None, False),
        (None, OWNER, "private", None, False),
        (OWNER, None, None, None, False),
        (OWNER, OWNER, "private", "business", False),
    ],
)
def test_owner_control_matrix(
    sender: int | None,
    chat: int | None,
    kind: str | None,
    business: str | None,
    accepted: bool,
) -> None:
    event = ControlEvent(1, sender, chat, kind, text="/purge", business_connection_id=business)
    assert is_owner_control(event, OWNER) is accepted


def test_inline_and_missing_sender_callbacks_are_rejected() -> None:
    inline = Update.model_validate(
        {
            "update_id": 1,
            "callback_query": {
                "id": "callback",
                "from": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "instance",
                "inline_message_id": "inline",
                "data": "purge:nonce",
            },
        }
    )
    event = normalize_update(inline)
    assert isinstance(event, ControlEvent) and not is_owner_control(event, OWNER)
    event = normalize_update(control_update(**{"from": None}))
    assert isinstance(event, ControlEvent) and not is_owner_control(event, OWNER)
    assert inline.callback_query is not None
    inaccessible = {
        "message_id": 1,
        "date": 0,
        "chat": {"id": OWNER, "type": "private"},
    }
    inline = inline.model_copy(
        update={
            "callback_query": inline.callback_query.model_copy(
                update={
                    "inline_message_id": None,
                    "message": Update.model_validate(
                        {"update_id": 2, "message": inaccessible}
                    ).message,
                }
            )
        }
    )
    event = normalize_update(inline)
    assert isinstance(event, ControlEvent) and not is_owner_control(event, OWNER)


def test_control_identity_distinguishes_source_envelopes_without_command_content() -> None:
    original = normalize_update(control_update(text="/purge PRIVATE_SECRET"))
    different_id = normalize_update(control_update(message_id=4, text="/status"))
    different_time = normalize_update(control_update(date=NOW + 1, text="/status"))
    assert original.identity() != different_id.identity()
    assert original.identity() != different_time.identity()
    assert "PRIVATE_SECRET" not in original.identity()


def test_unsupported_and_malformed_updates_have_sanitized_errors() -> None:
    event = normalize_update(Update.model_validate({"update_id": 1, "future_type": {"text": "x"}}))
    assert isinstance(event, IgnoredEvent)
    with pytest.raises(MalformedUpdate, match="^malformed_supported_update$"):
        normalize_update(business_update(business_connection_id=None))
    with pytest.raises(MalformedUpdate):
        normalize_update(Update(update_id=1))
    ambiguous = business_update().model_copy(update={"message": control_update().message})
    with pytest.raises(MalformedUpdate):
        normalize_update(ambiguous)


def test_connection_cache_refresh_expiry_foreign_disabled_and_uncertainty() -> None:
    async def scenario() -> None:
        transport = FakeTransport()
        cache = ConnectionCache(transport, OWNER)
        assert await cache.authorize("connection", NOW)
        assert await cache.authorize("connection", NOW + 59)
        assert transport.lookups == ["connection"]
        transport.info = ConnectionInfo("connection", OWNER, False, NOW)
        assert not await cache.authorize("connection", NOW + 60)
        assert cache.cached("connection") == ConnectionInfo("connection", OWNER, False, NOW + 60)
        transport.info = ConnectionInfo("connection", 999, True, NOW)
        cache.invalidate("connection")
        assert not await cache.authorize("connection", NOW + 61)
        transport.lookup_errors.append(TransientTelegramError())
        with pytest.raises(TransientTelegramError):
            await cache.authorize("connection", NOW + 121)
        assert cache.cached("connection") is None
        transport.info = ConnectionInfo("connection", OWNER, True, NOW)
        assert await cache.refresh(["connection"], NOW + 122) == [
            ConnectionInfo("connection", OWNER, True, NOW + 122)
        ]

    run(scenario())


def test_sequential_poll_commit_failure_keeps_same_update_and_offset() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(100), business_update(101)], []])
        attempted: list[int] = []
        committed: list[int] = []
        waits: list[float] = []
        engine: PollEngine

        async def apply(event: Event, now: int) -> None:
            attempted.append(event.update_id)
            if event.update_id == 101 and attempted.count(101) == 1:
                assert engine.offset == 101
                assert transport.offsets == [None]
                raise sqlite3.OperationalError("disk unavailable PRIVATE_SECRET")
            committed.append(event.update_id)

        async def sleep(delay: float) -> None:
            waits.append(delay)

        engine = PollEngine(
            transport, apply, ConnectionCache(transport, OWNER), sleep=sleep, clock=lambda: NOW
        )
        assert await engine.process_once() == 2
        assert attempted == [100, 101, 101] and committed == [100, 101]
        assert waits == [1]
        assert engine.offset == 102
        await engine.process_once()
        assert transport.offsets == [None, 102]

    run(scenario())


def test_restart_and_week_idle_never_seed_offset_from_old_update_ids() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(1000)], [business_update(5)]])
        now = [NOW]
        applied: list[int] = []

        async def apply(event: Event, stamp: int) -> None:
            applied.append(event.update_id)

        engine = PollEngine(
            transport, apply, ConnectionCache(transport, OWNER), clock=lambda: now[0]
        )
        await engine.process_once()
        now[0] += IDLE_RESET_SECONDS
        await engine.process_once()
        assert transport.offsets == [None, None] and engine.offset == 6
        restarted = PollEngine(transport, apply, ConnectionCache(transport, OWNER))
        await restarted.process_once()
        assert transport.offsets[-1] is None

    run(scenario())


def test_network_429_and_connection_uncertainty_retry_without_acknowledging() -> None:
    async def scenario() -> None:
        transport = FakeTransport([TransientTelegramError(7), [business_update(10)]])
        transport.lookup_errors.append(TransientTelegramError())
        applied: list[Event] = []
        waits: list[float] = []

        async def apply(event: Event, now: int) -> None:
            applied.append(event)

        async def sleep(delay: float) -> None:
            assert not applied
            waits.append(delay)

        engine = PollEngine(
            transport, apply, ConnectionCache(transport, OWNER), sleep=sleep, clock=lambda: NOW
        )
        await engine.process_once()
        assert waits == [7, 1] and transport.offsets == [None, None]
        assert len(applied) == 1 and isinstance(applied[0], MessageEvent)

    run(scenario())


def test_storage_retry_refreshes_connection_and_admission_timestamp() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(10)]])
        now = [NOW]
        admitted: list[tuple[int, bool]] = []
        cache = ConnectionCache(transport, OWNER)

        async def apply(event: Event, stamp: int) -> None:
            info = cache.cached("connection")
            assert info is not None
            admitted.append((stamp, info.enabled))
            if len(admitted) == 1:
                raise sqlite3.OperationalError("busy")

        async def sleep(delay: float) -> None:
            now[0] += 61
            transport.info = ConnectionInfo("connection", OWNER, False, now[0])

        engine = PollEngine(transport, apply, cache, clock=lambda: now[0], sleep=sleep)
        await engine.process_once()
        assert admitted == [(NOW, True), (NOW + 61, False)]
        assert len(transport.lookups) == 2

    run(scenario())


def test_apply_connection_uncertainty_retries_same_in_memory_event() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(10)]])
        attempted: list[int] = []
        waits: list[float] = []
        engine: PollEngine

        async def apply(event: Event, now: int) -> None:
            attempted.append(event.update_id)
            if len(attempted) == 1:
                raise TransientTelegramError(9)

        async def sleep(delay: float) -> None:
            assert engine.offset is None
            waits.append(delay)

        engine = PollEngine(
            transport, apply, ConnectionCache(transport, OWNER), sleep=sleep, clock=lambda: NOW
        )
        await engine.process_once()
        assert attempted == [10, 10] and waits == [9]
        assert transport.offsets == [None] and engine.offset == 11

    run(scenario())


def test_revoked_event_keeps_receipt_identity_and_exposes_denial_for_storage_gate() -> None:
    async def scenario() -> None:
        transport = FakeTransport(
            [
                [
                    business_update(),
                    control_update(
                        2,
                        **{
                            "from": {"id": 999, "is_bot": False, "first_name": "Foreign"},
                        },
                    ),
                ]
            ]
        )
        transport.info = ConnectionInfo("connection", 999, True, NOW)
        applied: list[Event] = []

        async def apply(event: Event, now: int) -> None:
            applied.append(event)
            if isinstance(event, MessageEvent):
                info = engine.connections.cached(event.connection_id)
                assert info is not None and info.owner_id != OWNER
            if isinstance(event, ControlEvent):
                assert not is_owner_control(event, OWNER)

        engine = PollEngine(transport, apply, ConnectionCache(transport, OWNER), clock=lambda: NOW)
        await engine.process_once()
        assert applied[0].identity() == normalize_update(business_update()).identity()
        assert isinstance(applied[0], MessageEvent) and isinstance(applied[1], ControlEvent)
        assert "PRIVATE_SECRET" not in repr(applied)

    run(scenario())


def test_preflight_runs_before_poll_and_each_apply_without_advancing_offset() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(10), business_update(11)]])
        calls: list[tuple[str, int | None]] = []
        engine: PollEngine

        async def preflight() -> None:
            calls.append(("preflight", engine.offset))

        async def apply(event: Event, now: int) -> None:
            calls.append(("apply", engine.offset))

        engine = PollEngine(
            transport,
            apply,
            ConnectionCache(transport, OWNER),
            clock=lambda: NOW,
            before_apply=preflight,
        )
        await engine.process_once()
        assert calls == [
            ("preflight", None),
            ("preflight", None),
            ("apply", None),
            ("preflight", 11),
            ("apply", 11),
        ]

    run(scenario())


def test_preflight_wait_refreshes_timestamp_immediately_before_apply() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(10)]])
        now = [NOW]
        applied_at: list[int] = []

        async def preflight() -> None:
            now[0] += 3600

        async def apply(event: Event, stamp: int) -> None:
            applied_at.append(stamp)

        engine = PollEngine(
            transport,
            apply,
            ConnectionCache(transport, OWNER),
            clock=lambda: now[0],
            before_apply=preflight,
        )
        await engine.process_once()
        assert applied_at == [NOW + 7200]

    run(scenario())


def test_connection_event_invalidates_enabled_cache_before_apply() -> None:
    async def scenario() -> None:
        update = Update.model_validate(
            {
                "update_id": 1,
                "business_connection": {
                    "id": "connection",
                    "user": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                    "user_chat_id": OWNER,
                    "date": NOW,
                    "is_enabled": False,
                },
            }
        )
        transport = FakeTransport([[update]])
        cache = ConnectionCache(transport, OWNER)
        assert await cache.authorize("connection", NOW)

        async def apply(event: Event, now: int) -> None:
            assert cache.cached("connection") is None
            assert isinstance(event, ConnectionEvent) and not event.enabled

        engine = PollEngine(transport, apply, cache, clock=lambda: NOW)
        await engine.process_once()

    run(scenario())


def test_fatal_error_stops_before_later_updates_and_cancellation_replays() -> None:
    async def scenario() -> None:
        transport = FakeTransport([[business_update(1), business_update(2)]])

        async def fatal(event: Event, now: int) -> None:
            raise RuntimeError("programming failure")

        engine = PollEngine(transport, fatal, ConnectionCache(transport, OWNER), clock=lambda: NOW)
        with pytest.raises(RuntimeError):
            await engine.process_once()
        assert engine.offset is None and transport.offsets == [None]
        transport = FakeTransport([[business_update(1)]])

        async def disk_error(event: Event, now: int) -> None:
            raise sqlite3.OperationalError("full")

        async def cancel(delay: float) -> None:
            raise asyncio.CancelledError

        engine = PollEngine(transport, disk_error, ConnectionCache(transport, OWNER), sleep=cancel)
        with pytest.raises(asyncio.CancelledError):
            await engine.process_once()
        assert engine.offset is None
        conflict_transport = FakeTransport([PollingConflict("polling_conflict")])
        engine = PollEngine(conflict_transport, fatal, ConnectionCache(conflict_transport, OWNER))
        with pytest.raises(PollingConflict):
            await engine.process_once()

    run(scenario())


def test_adapter_limits_plain_sends_webhook_and_sanitized_failures() -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        try:
            transport.bot.get_updates = AsyncMock(return_value=[])
            await transport.get_updates(None)
            call = transport.bot.get_updates.call_args.kwargs
            assert call["offset"] is None and call["limit"] == 20
            assert call["allowed_updates"] == list(ALLOWED_UPDATES)
            transport.bot.send_message = AsyncMock()
            await transport.send_text(OWNER, "<b>plain</b> https://example.com")
            call = transport.bot.send_message.call_args.kwargs
            assert call["parse_mode"] is None and call["link_preview_options"].is_disabled
            assert "business_connection_id" not in call
            transport.bot.get_webhook_info = AsyncMock(
                return_value=WebhookInfo(
                    url="https://PRIVATE_SECRET.example",
                    has_custom_certificate=False,
                    pending_update_count=0,
                )
            )
            with pytest.raises(TelegramFailure, match="active_webhook") as error:
                await transport.validate_polling()
            assert "PRIVATE_SECRET" not in str(error.value)
            method = GetUpdates()
            errors = [
                (TelegramNetworkError(method, "PRIVATE_SECRET"), TransientTelegramError),
                (TelegramRetryAfter(method, "PRIVATE_SECRET", 8), TransientTelegramError),
                (TelegramConflictError(method, "PRIVATE_SECRET"), PollingConflict),
                (TelegramBadRequest(method, "PRIVATE_SECRET"), TelegramFailure),
            ]
            for raw, expected in errors:
                transport.bot.get_updates = AsyncMock(side_effect=raw)
                with pytest.raises(expected) as error:
                    await transport.get_updates(None)
                assert "PRIVATE_SECRET" not in str(error.value)
            transport.bot.get_business_connection = AsyncMock(
                side_effect=TelegramBadRequest(method, "PRIVATE_SECRET")
            )
            with pytest.raises(ConnectionUnavailable) as error:
                await transport.get_business_connection("stale")
            assert "PRIVATE_SECRET" not in str(error.value)
            transport.bot.get_business_connection = AsyncMock(
                side_effect=TelegramUnauthorizedError(method, "PRIVATE_SECRET")
            )
            with pytest.raises(TelegramFailure) as error:
                await transport.get_business_connection("stale")
            assert not isinstance(error.value, ConnectionUnavailable)
            transport.bot.get_business_connection = AsyncMock(
                side_effect=TelegramNetworkError(method, "PRIVATE_SECRET")
            )
            with pytest.raises(TransientTelegramError):
                await transport.get_business_connection("stale")
        finally:
            await transport.close()

    run(scenario())


def test_unavailable_connection_is_disabled_without_blocking_other_scopes(tmp_path: Path) -> None:
    class Source:
        async def get_business_connection(self, connection_id: str) -> ConnectionInfo:
            if connection_id == "stale":
                raise ConnectionUnavailable("connection_unavailable")
            return ConnectionInfo(connection_id, OWNER, True, NOW)

    async def scenario() -> None:
        store = await Storage(tmp_path / "archive.db", OWNER, 456).open()
        try:
            await store.call(store.verify_connection, "stale", OWNER, True, NOW - 1)
            cache = ConnectionCache(Source(), OWNER)
            infos = await cache.refresh(["live-a", "stale", "live-b"], NOW)
            assert [info.enabled for info in infos] == [True, False, True]
            for info in infos:
                await store.call(
                    store.verify_connection,
                    info.id,
                    info.owner_id,
                    info.enabled,
                    info.checked_at,
                )
            assert not await cache.authorize("stale", NOW)
            assert await cache.authorize("live-b", NOW)
            assert await store.call(
                lambda: store.db.execute(
                    "SELECT enabled FROM connections WHERE connection_id='stale'"
                ).fetchone()[0]
            ) == 0
        finally:
            await store.close()

    run(scenario())


def test_file_adapter_rejects_unsafe_paths_and_external_redirects() -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        try:
            for path in (
                "https://evil.example",
                "../file",
                "/file",
                "documents//file",
                "documents/file?token=PRIVATE_SECRET",
                "documents/file name",
            ):
                with pytest.raises(TelegramFailure, match="unsafe_telegram_file_path"):
                    await anext(transport.stream_file(path))
            session = MagicMock()
            session.__aenter__ = AsyncMock(return_value=session)
            session.__aexit__ = AsyncMock(return_value=False)
            response = MagicMock()
            response.status = 302
            response.__aenter__ = AsyncMock(return_value=response)
            response.__aexit__ = AsyncMock(return_value=False)
            session.get.return_value = response
            with patch("histoire.telegram.ClientSession", return_value=session):
                with pytest.raises(TelegramFailure, match="telegram_file_unavailable"):
                    await anext(transport.stream_file("documents/file.bin"))
            assert session.get.call_args.kwargs["allow_redirects"] is False
            assert session.get.call_args.args[0].startswith("https://api.telegram.org/file/bot")
        finally:
            await transport.close()

    run(scenario())


@pytest.mark.parametrize(
    ("kind", "extension"),
    [
        ("photo", "jpg"),
        ("video", "mp4"),
        ("voice", "ogg"),
        ("document", "bin"),
        ("video_note", "mp4"),
        ("sticker", "webp"),
    ],
)
def test_media_adapter_sends_saved_bytes_via_matching_bot_method(
    tmp_path: Path,
    kind: str,
    extension: str,
) -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        path = tmp_path / "PRIVATE_ORIGINAL_FILENAME"
        path.write_bytes(b"saved original bytes")
        mocks = {
            name: AsyncMock()
            for name in ("photo", "video", "voice", "document", "video_note", "sticker")
        }
        try:
            for name, mock in mocks.items():
                setattr(transport.bot, "send_" + name, mock)
            await transport.send_media(OWNER, kind, path)
            call = mocks[kind].call_args
            assert call.args[0] == OWNER
            upload = call.args[1]
            assert isinstance(upload, BufferedInputFile)
            assert upload.data == b"saved original bytes"
            assert upload.filename == "histoire." + extension
            assert call.kwargs == {"request_timeout": 30}
            assert all(
                mock.await_count == (1 if name == kind else 0) for name, mock in mocks.items()
            )
            path.write_bytes(b"changed after read")
            assert upload.data == b"saved original bytes"
        finally:
            await transport.close()

    run(scenario())


def test_media_adapter_rejects_unsafe_local_files_without_network(tmp_path: Path) -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        transport.bot.send_document = AsyncMock()
        original = tmp_path / "original"
        original.write_bytes(b"KEEP")
        link = tmp_path / "symlink"
        link.symlink_to(original)
        fifo = tmp_path / "fifo"
        os.mkfifo(fifo)
        large = tmp_path / "large"
        with large.open("wb") as stream:
            stream.truncate(20 * 1024**2 + 1)
        try:
            for path in (link, fifo, tmp_path, large, tmp_path / "PRIVATE_MISSING"):
                with pytest.raises(TelegramFailure, match="^local_media_unavailable$") as error:
                    await transport.send_media(OWNER, "document", path)
                assert "PRIVATE_MISSING" not in str(error.value)
            with pytest.raises(TelegramFailure, match="unsupported_media_kind"):
                await transport.send_media(OWNER, "unsupported", original)
            transport.bot.send_document.assert_not_awaited()
            assert original.read_bytes() == b"KEEP"
        finally:
            await transport.close()

    run(scenario())


def test_media_adapter_sanitizes_network_failure(tmp_path: Path) -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        path = tmp_path / "media"
        path.write_bytes(b"media")
        transport.bot.send_document = AsyncMock(
            side_effect=TelegramNetworkError(GetUpdates(), "PRIVATE_TOKEN_URL")
        )
        try:
            with pytest.raises(TransientTelegramError) as error:
                await transport.send_media(OWNER, "document", path)
            assert "PRIVATE_TOKEN_URL" not in str(error.value)
        finally:
            await transport.close()

    run(scenario())


@pytest.mark.parametrize(
    "fields,expected",
    [
        ({"username": "friend", "first_name": "Name"}, "@friend"),
        ({"first_name": "First", "last_name": "Last"}, "First Last"),
        ({"first_name": "Line\nNew\x00Name"}, "Line New Name"),
        ({}, None),
    ],
)
def test_chat_label_uses_peer_chat_metadata(fields: dict[str, str], expected: str | None) -> None:
    update = business_update(chat={"id": 456, "type": "private", **fields})
    event = normalize_update(update)
    assert isinstance(event, MessageEvent)
    assert event.chat_label == expected
    deletion = Update.model_validate(
        {
            "update_id": 2,
            "deleted_business_messages": {
                "business_connection_id": "connection",
                "chat": {"id": 456, "type": "private", **fields},
                "message_ids": [3],
            },
        }
    )
    deleted = normalize_update(deletion)
    assert isinstance(deleted, DeletionEvent)
    assert deleted.chat_label == expected
    assert expected is None or expected not in event.identity()


def test_business_message_preserves_sender_identity() -> None:
    event = normalize_update(
        business_update(**{"from": {"id": OWNER, "is_bot": False, "first_name": "Owner"}})
    )
    assert isinstance(event, MessageEvent)
    assert event.sender_id == OWNER


def test_export_adapter_sends_bounded_plain_document() -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        transport.bot.send_document = AsyncMock()
        try:
            await transport.send_document(OWNER, "archive.jsonl", b'{"text":"example"}\n', "Export")
            call = transport.bot.send_document.call_args
            assert call.args[0] == OWNER
            assert call.args[1].filename == "archive.jsonl"
            assert call.args[1].data == b'{"text":"example"}\n'
            assert call.kwargs["parse_mode"] is None
            with pytest.raises(TelegramFailure, match="export_too_large"):
                await transport.send_document(OWNER, "archive.jsonl", b"x" * (1024**2 + 1), "")
            assert transport.bot.send_document.await_count == 1
        finally:
            await transport.close()

    run(scenario())


@pytest.mark.parametrize(
    ("is_animated", "is_video"),
    [(False, False), (True, False), (False, True)],
    ids=["static-webp", "animated-tgs", "video-webm"],
)
def test_sticker_normalization(is_animated: bool, is_video: bool) -> None:
    event = normalize_update(
        business_update(
            text=None,
            sticker={
                "file_id": "sticker-file",
                "file_unique_id": "unique",
                "type": "regular",
                "width": 512,
                "height": 512,
                "is_animated": is_animated,
                "is_video": is_video,
                "file_size": 123,
            },
        )
    )
    assert isinstance(event, MessageEvent)
    assert len(event.media) == 1
    assert event.media[0].kind == "sticker"
    assert event.media[0].file_id == "sticker-file"
    assert event.media[0].file_unique_id == "unique"
    assert event.media[0].expected_size == 123


@pytest.mark.parametrize(
    ("data", "extension"),
    [
        (b"RIFF\x24\x00\x00\x00WEBPpayload", "webp"),
        (b"\x1f\x8bpayload", "tgs"),
        (b"\x1a\x45\xdf\xa3payload", "webm"),
    ],
    ids=["static-webp", "animated-tgs", "video-webm"],
)
def test_sticker_upload_extension_from_saved_bytes(
    tmp_path: Path, data: bytes, extension: str
) -> None:
    async def scenario() -> None:
        transport = AiogramTransport("123456:" + "a" * 35)
        path = tmp_path / "opaque-saved-name"
        path.write_bytes(data)
        try:
            transport.bot.send_sticker = AsyncMock()
            await transport.send_media(OWNER, "sticker", path)
            upload = transport.bot.send_sticker.call_args.args[1]
            assert upload.filename == "histoire." + extension
            assert upload.data == data
        finally:
            await transport.close()

    run(scenario())
