# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Small transport-independent events. Never log their private fields."""

import json
from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True, slots=True)
class MediaAttachment:
    kind: Literal["photo", "video", "voice", "document", "video_note", "sticker"]
    file_id: str = field(repr=False)
    file_unique_id: str | None = field(default=None, repr=False)
    expected_size: int | None = None
    original_name: str | None = field(default=None, repr=False)
    mime_type: str | None = None


@dataclass(frozen=True, slots=True)
class CapturedMedia:
    """Media re-delivered inside ``reply_to_message`` for a hidden (view-once) original."""

    # TOS-GRAY: see docs/view-once-capture.md before changing this contract.
    message_id: int = field(repr=False)
    created_at: int
    media: tuple[MediaAttachment, ...] = field(repr=False)
    caption: str | None = field(default=None, repr=False)
    sender_id: int | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class MessageEvent:
    update_id: int
    connection_id: str = field(repr=False)
    chat_id: int = field(repr=False)
    message_id: int = field(repr=False)
    created_at: int
    source_at: int
    edited: bool = False
    text: str | None = field(default=None, repr=False)
    caption: str | None = field(default=None, repr=False)
    media: tuple[MediaAttachment, ...] = field(default=(), repr=False)
    chat_type: str = "private"
    media_group_id: str | None = field(default=None, repr=False)
    chat_label: str | None = field(default=None, repr=False)

    sender_id: int | None = field(default=None, repr=False)
    capture: CapturedMedia | None = field(default=None, repr=False)

    def identity(self) -> str:
        return json.dumps(
            (
                "edit" if self.edited else "message",
                self.connection_id,
                self.chat_id,
                self.message_id,
                self.created_at,
                self.source_at,
                None
                if self.capture is None
                else (
                    self.capture.message_id,
                    tuple(item.file_unique_id for item in self.capture.media),
                ),
            )
        )


@dataclass(frozen=True, slots=True)
class DeletionEvent:
    update_id: int
    connection_id: str = field(repr=False)
    chat_id: int = field(repr=False)
    message_ids: tuple[int, ...] = field(repr=False)
    chat_label: str | None = field(default=None, repr=False)

    def identity(self) -> str:
        return json.dumps(("delete", self.connection_id, self.chat_id, self.message_ids))


@dataclass(frozen=True, slots=True)
class ConnectionEvent:
    update_id: int
    connection_id: str = field(repr=False)
    owner_id: int = field(repr=False)
    enabled: bool
    checked_at: int

    def identity(self) -> str:
        return json.dumps(("connection", self.connection_id, self.owner_id, self.enabled))


@dataclass(frozen=True, slots=True)
class ControlEvent:
    update_id: int
    sender_id: int | None = field(repr=False)
    chat_id: int | None = field(repr=False)
    chat_type: str | None
    text: str | None = field(default=None, repr=False)
    callback_data: str | None = field(default=None, repr=False)
    callback_id: str | None = field(default=None, repr=False)
    business_connection_id: str | None = field(default=None, repr=False)
    source_message_id: int | None = field(default=None, repr=False)
    source_at: int | None = None

    def identity(self) -> str:
        return json.dumps(
            (
                "callback" if self.callback_id else "command",
                self.sender_id,
                self.chat_id,
                self.chat_type,
                self.callback_id,
                self.business_connection_id,
                self.source_message_id,
                self.source_at,
            )
        )


@dataclass(frozen=True, slots=True)
class IgnoredEvent:
    update_id: int
    reason: str

    def identity(self) -> str:
        return json.dumps(("ignored", self.reason))


type Event = MessageEvent | DeletionEvent | ConnectionEvent | ControlEvent | IgnoredEvent
