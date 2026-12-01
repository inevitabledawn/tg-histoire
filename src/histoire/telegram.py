# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Telegram normalization, sanitized API access, and commit-ordered polling."""

import asyncio
import os
import sqlite3
import stat
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.telegram import PRODUCTION
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramConflictError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import (
    BufferedInputFile,
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    Update,
    User,
)
from aiogram.types import File as TelegramFile
from aiohttp import ClientError, ClientSession, ClientTimeout
from pydantic import ValidationError

from histoire.access import ConnectionInfo, ConnectionUnavailable
from histoire.events import (
    CapturedMedia,
    ConnectionEvent,
    ControlEvent,
    DeletionEvent,
    Event,
    IgnoredEvent,
    MediaAttachment,
    MessageEvent,
)
from histoire.settings_menu import SettingsMenu

ALLOWED_UPDATES = (
    "business_connection",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
    "message",
    "callback_query",
)
IDLE_RESET_SECONDS = 7 * 24 * 60 * 60


class TelegramFailure(RuntimeError):
    """A sanitized permanent transport failure."""


class PollingConflict(TelegramFailure):
    pass


class MalformedUpdate(TelegramFailure):
    pass


class TransientTelegramError(TelegramFailure):
    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__("telegram_retry_required")
        self.retry_after = retry_after


def _integer(value: object, *, positive: bool = True) -> int:
    if type(value) is not int or not (1 if positive else 0) <= value <= 2**63 - 1:
        raise ValueError
    return value


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ValueError
    return value


def _timestamp(value: datetime | int) -> int:
    if isinstance(value, int):
        return _integer(value)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError
    return _integer(int(value.timestamp()))


def chat_label(chat: Chat) -> str | None:
    value = (
        ("@" + chat.username)
        if chat.username
        else " ".join(part for part in (chat.first_name, chat.last_name) if part)
    )
    cleaned = " ".join("".join(char if char.isprintable() else " " for char in value).split())
    return cleaned[:128] or None


def _media(message: Message) -> tuple[MediaAttachment, ...]:
    # Live and paid photos have distinct semantics even when Telegram also supplies a photo.
    if message.live_photo is not None or message.paid_media is not None:
        return ()
    if message.photo:
        photo = max(message.photo, key=lambda size: size.width * size.height)
        return (
            MediaAttachment(
                "photo", _identifier(photo.file_id), photo.file_unique_id, photo.file_size
            ),
        )
    kinds: tuple[Literal["video", "voice", "document", "video_note", "sticker"], ...] = (
        "video",
        "voice",
        "document",
        "video_note",
        "sticker",
    )
    for kind in kinds:
        attachment = getattr(message, kind)
        if attachment is not None:
            return (
                MediaAttachment(
                    kind,
                    _identifier(attachment.file_id),
                    attachment.file_unique_id,
                    attachment.file_size,
                    getattr(attachment, "file_name", None),
                    getattr(attachment, "mime_type", None),
                ),
            )
    return ()


def _capture(message: Message) -> CapturedMedia | None:
    """View-once originals arrive stripped; a reply re-delivers them in ``reply_to_message``."""

    # TOS-GRAY: see docs/view-once-capture.md; must stay inert without reply_to_message.
    original = message.reply_to_message
    if original is None:
        return None
    media = _media(original)
    if not media:
        return None
    try:
        return CapturedMedia(
            _integer(original.message_id),
            _timestamp(original.date),
            media,
            original.caption,
            original.from_user.id if original.from_user else None,
        )
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def normalize_update(update: Update, *, now: int | None = None) -> Event:
    """Keep only archive inputs; malformed supported events fail without their payload."""
    try:
        update_id = _integer(update.update_id, positive=False)
        populated = [
            name
            for name in type(update).model_fields
            if name != "update_id" and getattr(update, name) is not None
        ]
        if len(populated) != 1:
            if not populated and update.model_extra:
                return IgnoredEvent(update_id, "unsupported_update")
            raise ValueError
        kind = populated[0]
        if kind not in ALLOWED_UPDATES:
            return IgnoredEvent(update_id, "unsupported_update")
        if kind == "business_connection":
            connection = update.business_connection
            assert connection is not None
            if type(connection.is_enabled) is not bool:
                raise ValueError
            return ConnectionEvent(
                update_id,
                _identifier(connection.id),
                _integer(connection.user.id),
                connection.is_enabled,
                int(time.time()) if now is None else now,
            )
        if kind == "deleted_business_messages":
            deletion = update.deleted_business_messages
            assert deletion is not None
            if deletion.chat.type != "private":
                return IgnoredEvent(update_id, "business_chat_not_private")
            message_ids = tuple(_integer(value) for value in deletion.message_ids)
            if not message_ids:
                raise ValueError
            return DeletionEvent(
                update_id,
                _identifier(deletion.business_connection_id),
                _integer(deletion.chat.id),
                message_ids,
                chat_label(deletion.chat),
            )
        if kind in {"business_message", "edited_business_message"}:
            message = getattr(update, kind)
            if message.chat.type != "private":
                return IgnoredEvent(update_id, "business_chat_not_private")
            if message.ephemeral_message_id is not None:
                return IgnoredEvent(update_id, "ephemeral_message")
            edited = kind == "edited_business_message"
            return MessageEvent(
                update_id,
                _identifier(message.business_connection_id),
                _integer(message.chat.id),
                _integer(message.message_id),
                _timestamp(message.date),
                _timestamp(message.edit_date if edited else message.date),
                edited,
                message.text,
                message.caption,
                _media(message),
                message.chat.type,
                message.media_group_id,
                chat_label(message.chat),
                sender_id=message.from_user.id if message.from_user else None,
                capture=_capture(message),
            )
        if kind == "message":
            message = update.message
            assert message is not None
            return ControlEvent(
                update_id,
                message.from_user.id if message.from_user else None,
                message.chat.id,
                message.chat.type,
                text=message.text,
                business_connection_id=message.business_connection_id,
                source_message_id=_integer(message.message_id),
                source_at=_timestamp(message.date),
            )
        callback = update.callback_query
        assert callback is not None
        callback_message = callback.message if isinstance(callback.message, Message) else None
        if callback_message is not None and callback_message.date.timestamp() <= 0:
            callback_message = None
        return ControlEvent(
            update_id,
            callback.from_user.id if callback.from_user else None,
            callback_message.chat.id if callback_message else None,
            callback_message.chat.type if callback_message else None,
            callback_data=callback.data,
            callback_id=_identifier(callback.id),
            business_connection_id=getattr(callback_message, "business_connection_id", None),
            source_message_id=_integer(callback_message.message_id) if callback_message else None,
            source_at=_timestamp(callback_message.date) if callback_message else None,
        )
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise MalformedUpdate("malformed_supported_update") from None


class PollTransport(Protocol):
    async def get_updates(self, offset: int | None) -> list[Update]: ...


async def _no_preflight() -> None:
    return None


class PollConnections(Protocol):
    def invalidate(self, connection_id: str) -> None: ...

    async def authorize(self, connection_id: str, now: int) -> bool: ...


class PollEngine:
    def __init__(
        self,
        transport: PollTransport,
        apply: Callable[[Event, int], Awaitable[object]],
        connections: PollConnections,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
        before_apply: Callable[[], Awaitable[None]] = _no_preflight,
    ) -> None:
        self.transport = transport
        self.apply = apply
        self.connections = connections
        self.sleep = sleep
        self.clock = clock
        self.before_apply = before_apply
        self.offset: int | None = None
        self.last_poll_at: int | None = None
        self.last_commit_at: int | None = None
        self.pause_reason: str | None = None
        self._last_update_at = clock()
        self._stopping = False

    def stop(self) -> None:
        self._stopping = True

    async def _network[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        attempt = 0
        while True:
            try:
                result = await operation()
                self.pause_reason = None
                return result
            except TransientTelegramError as error:
                self.pause_reason = "telegram_retry"
                await self.sleep(max(min(2 ** min(attempt, 6), 60), error.retry_after or 0))
                attempt += 1

    async def process_once(self) -> int:
        if self.clock() - self._last_update_at >= IDLE_RESET_SECONDS:
            self.offset = None

        async def poll() -> list[Update]:
            await self.before_apply()
            return await self.transport.get_updates(self.offset)

        updates = await self._network(poll)
        self.last_poll_at = int(self.clock())
        processed = 0
        for update in updates:
            if self._stopping:
                break
            self._last_update_at = self.clock()
            now = int(self.clock())
            event = normalize_update(update, now=now)
            if isinstance(event, ConnectionEvent):
                self.connections.invalidate(event.connection_id)
            attempt = 0
            while True:
                try:
                    now = int(self.clock())
                    await self.before_apply()
                    if isinstance(event, (MessageEvent, DeletionEvent)):
                        connection_id = event.connection_id

                        async def authorize(connection_id: str = connection_id) -> bool:
                            return await self.connections.authorize(
                                connection_id, int(self.clock())
                            )

                        # Storage decides admission; preserving event identity makes replay safe.
                        await self._network(authorize)
                    now = int(self.clock())
                    await self.apply(event, now)
                    break
                except sqlite3.Error:
                    self.pause_reason = "storage_retry"
                    await self.sleep(min(2 ** min(attempt, 6), 60))
                    attempt += 1
                except TransientTelegramError as error:
                    self.pause_reason = "telegram_retry"
                    await self.sleep(max(min(2 ** min(attempt, 6), 60), error.retry_after or 0))
                    attempt += 1
            self.pause_reason = None
            self.last_commit_at = int(self.clock())
            self.offset = event.update_id + 1
            processed += 1
        return processed

    async def run(self) -> None:
        while not self._stopping:
            await self.process_once()


class AiogramTransport:
    def __init__(self, token: str, batch_size: int = 20, poll_timeout: int = 30) -> None:
        if not 1 <= batch_size <= 100 or not 0 <= poll_timeout <= 50:
            raise TelegramFailure("invalid_poll_configuration")
        try:
            self.bot = Bot(
                token, default=DefaultBotProperties(parse_mode=None, link_preview_is_disabled=True)
            )
        except ValueError:
            raise TelegramFailure("invalid_bot_token") from None
        self.batch_size = batch_size
        self.poll_timeout = poll_timeout

    async def _request[T](self, request: Awaitable[T], *, connection_lookup: bool = False) -> T:
        try:
            return await request
        except TelegramRetryAfter as error:
            raise TransientTelegramError(float(error.retry_after)) from None
        except TelegramConflictError:
            raise PollingConflict("polling_conflict") from None
        except TelegramUnauthorizedError:
            raise TelegramFailure("telegram_authentication_failed") from None
        except (TelegramNetworkError, TelegramServerError, OSError, TimeoutError):
            raise TransientTelegramError() from None
        except ValidationError:
            raise MalformedUpdate("invalid_telegram_response") from None
        except TelegramBadRequest:
            if connection_lookup:
                raise ConnectionUnavailable("connection_unavailable") from None
            raise TelegramFailure("telegram_api_failed") from None
        except TelegramAPIError:
            raise TelegramFailure("telegram_api_failed") from None

    async def get_updates(self, offset: int | None) -> list[Update]:
        return await self._request(
            self.bot.get_updates(
                offset=offset,
                limit=self.batch_size,
                timeout=self.poll_timeout,
                allowed_updates=list(ALLOWED_UPDATES),
                request_timeout=self.poll_timeout + 10,
            )
        )

    async def get_business_connection(self, connection_id: str) -> ConnectionInfo:
        value = await self._request(
            self.bot.get_business_connection(connection_id, request_timeout=30),
            connection_lookup=True,
        )
        return ConnectionInfo(value.id, value.user.id, value.is_enabled, int(time.time()))

    async def get_me(self) -> User:
        return await self._request(self.bot.get_me(request_timeout=30))

    async def validate_polling(self) -> None:
        info = await self._request(self.bot.get_webhook_info(request_timeout=30))
        if info.url:
            raise TelegramFailure("active_webhook_remove_it_before_polling")

    async def send_text(self, chat_id: int, text: str) -> None:
        await self._request(
            self.bot.send_message(
                chat_id,
                text,
                parse_mode=None,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                request_timeout=30,
            )
        )

    async def answer_callback(self, callback_id: str) -> None:
        await self._request(self.bot.answer_callback_query(callback_id, request_timeout=10))

    async def send_settings(
        self, chat_id: int, menu: SettingsMenu, message_id: int | None = None
    ) -> None:
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=label, callback_data=data) for label, data in row]
                for row in menu.rows
            ]
        )
        if message_id is not None:
            try:
                await self.bot.edit_message_text(
                    text=menu.text,
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=keyboard,
                    parse_mode=None,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                    request_timeout=30,
                )
                return
            except TelegramBadRequest as error:
                if "message is not modified" in error.message.lower():
                    return
                # The owner may have deleted the menu; recreate it in the verified owner chat.
            except (TelegramAPIError, OSError, TimeoutError):
                raise TelegramFailure("settings_delivery_failed") from None
        await self._request(
            self.bot.send_message(
                chat_id=chat_id,
                text=menu.text,
                reply_markup=keyboard,
                parse_mode=None,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                request_timeout=30,
            )
        )

    async def send_document(self, chat_id: int, filename: str, data: bytes, caption: str) -> None:
        if len(data) > 1024 * 1024:
            raise TelegramFailure("export_too_large")
        await self._request(
            self.bot.send_document(
                chat_id,
                BufferedInputFile(data, filename=filename),
                caption=caption,
                parse_mode=None,
                request_timeout=30,
            )
        )

    async def send_media(self, chat_id: int, kind: str, path: Path) -> None:
        extensions = {
            "photo": "jpg",
            "video": "mp4",
            "voice": "ogg",
            "document": "bin",
            "video_note": "mp4",
            "sticker": "webp",
        }
        if kind not in extensions:
            raise TelegramFailure("unsupported_media_kind")
        limit = 20 * 1024**2
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise TelegramFailure("local_media_unavailable")
                data = stream.read(limit + 1)
                if len(data) > limit or len(data) != info.st_size:
                    raise TelegramFailure("local_media_unavailable")
        except (OSError, ValueError):
            raise TelegramFailure("local_media_unavailable") from None
        if kind == "sticker":
            if data.startswith(b"\x1f\x8b"):
                extensions[kind] = "tgs"
            elif data.startswith(b"\x1a\x45\xdf\xa3"):
                extensions[kind] = "webm"
        upload = BufferedInputFile(data, filename="histoire." + extensions[kind])
        await self._request(getattr(self.bot, "send_" + kind)(chat_id, upload, request_timeout=30))

    async def get_file(self, file_id: str) -> TelegramFile:
        return await self._request(self.bot.get_file(file_id, request_timeout=30))

    async def stream_file(self, file_path: str) -> AsyncIterator[bytes]:
        if (
            not file_path
            or len(file_path) > 4096
            or file_path.startswith("/")
            or any(part in ("", ".", "..") for part in file_path.split("/"))
            or any(
                not (char.isascii() and (char.isalnum() or char in "_-/ .")) for char in file_path
            )
            or " " in file_path
        ):
            raise TelegramFailure("unsafe_telegram_file_path")
        url = PRODUCTION.file_url(self.bot.token, file_path)
        try:
            async with ClientSession(timeout=ClientTimeout(total=45)) as session:
                async with session.get(url, allow_redirects=False) as response:
                    if response.status == 429 or response.status >= 500:
                        raise TransientTelegramError(60 if response.status == 429 else None)
                    if response.status != 200:
                        raise TelegramFailure("telegram_file_unavailable")
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        yield chunk
        except (ClientError, OSError, TimeoutError):
            raise TransientTelegramError() from None

    async def close(self) -> None:
        await self.bot.session.close()
