# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Single-owner SQLite storage. Every operation runs on one dedicated thread.

Use ``await store.call(store.apply, event, now)``. A callback submitted through
``transaction(fn)`` receives the SQLite connection; callbacks must never await or
perform network I/O. The connection must not escape the worker callback.
"""

import asyncio
import inspect
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

from .events import ConnectionEvent, ControlEvent, DeletionEvent, IgnoredEvent, MessageEvent
from .filesystem import private_directory

T = TypeVar("T")
SCHEMA_VERSION = 9
SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3, 4, 5, 6, 7, 8, 9)


class StorageError(RuntimeError):
    """Sanitized storage boundary failure."""


class IdentityConflict(StorageError):
    """The same receipt ID now identifies a different event; ingestion must halt."""


@dataclass(frozen=True, slots=True)
class ApplyResult:
    outcome: str
    reason: str | None = None
    command_result: Any = None


class Storage:
    def __init__(
        self,
        path: Path,
        owner_id: int,
        bot_id: int,
        *,
        default_retention_days: int = 30,
        default_notification_mode: str = "event_only",
        default_media_enabled: bool = False,
        max_media_jobs: int = 100,
        max_notification_jobs: int = 1000,
        max_file_bytes: int = 10 * 1024**2,
    ) -> None:
        if (
            type(owner_id) is not int
            or type(bot_id) is not int
            or not (0 < owner_id < 2**63 and 0 < bot_id < 2**63)
        ):
            raise StorageError("invalid_installation_identity")
        if (
            type(default_retention_days) is not int
            or not 0 <= default_retention_days <= 3650
            or default_notification_mode not in ("off", "event_only", "full_text")
        ):
            raise StorageError("invalid_settings")
        if (
            not 1 <= max_media_jobs <= 100
            or not 1 <= max_notification_jobs <= 1000
            or not 1 <= max_file_bytes <= 20 * 1024**2
        ):
            raise StorageError("invalid_resource_ceiling")
        self.path = Path(path)
        self.owner_id, self.bot_id = owner_id, bot_id
        self.defaults = (
            default_retention_days,
            default_notification_mode,
            bool(default_media_enabled),
        )
        self.max_media_jobs, self.max_notification_jobs = max_media_jobs, max_notification_jobs
        self.max_file_bytes = max_file_bytes
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="histoire-db")
        self._thread_id: int | None = None
        self._db: sqlite3.Connection | None = None
        self._closed = False

    @property
    def db(self) -> sqlite3.Connection:
        if threading.get_ident() != self._thread_id or self._db is None:
            raise StorageError("database_outside_worker")
        return self._db

    async def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if self._closed:
            raise StorageError("database_closed")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: fn(*args, **kwargs))

    async def open(self) -> "Storage":
        await self.call(self._open)
        return self

    async def __aenter__(self) -> "Storage":
        return await self.open()

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if not self._closed:
            await self.call(self._close)
            self._closed = True
            self._executor.shutdown(wait=True)

    def _close(self) -> None:
        if self._db is not None:
            self.db.close()
            self._db = None

    def _open(self) -> None:
        if self._db is not None:
            return
        self._thread_id = threading.get_ident()
        private_directory(self.path.parent)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        self.path.chmod(0o600)
        self._db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, *SUPPORTED_SCHEMA_VERSIONS):
                raise StorageError("unsupported_schema_version")
            if version:
                identity = self.db.execute("SELECT * FROM installation").fetchone()
                if identity is None or (
                    identity["owner_id"] != self.owner_id
                    or identity["bot_id"] != self.bot_id
                    or identity["schema_version"] != version
                ):
                    raise StorageError("installation_identity_mismatch")
            if version < SCHEMA_VERSION:
                migrations = Path(__file__).parent / "migrations"
                scripts = [
                    next(migrations.glob(f"{target:03d}_*.sql")).read_text()
                    for target in range(version + 1, SCHEMA_VERSION + 1)
                ]
                try:
                    self.db.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + "\n".join(scripts)
                        + f"\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;"
                    )
                except BaseException:
                    if self.db.in_transaction:
                        self.db.rollback()
                    raise

            def bind(db: sqlite3.Connection) -> None:
                row = db.execute("SELECT * FROM installation").fetchone()
                if row and (
                    row["owner_id"] != self.owner_id
                    or row["bot_id"] != self.bot_id
                    or row["schema_version"] != SCHEMA_VERSION
                ):
                    raise StorageError("installation_identity_mismatch")
                db.execute(
                    "INSERT OR IGNORE INTO installation VALUES(1,?,?,?)",
                    (self.owner_id, self.bot_id, SCHEMA_VERSION),
                )
                db.execute(
                    "INSERT OR IGNORE INTO settings(singleton,retention_days,notification_mode,m"
                    "edia_enabled) VALUES(1,?,?,?)",
                    self.defaults,
                )
                capture_paused = (
                    (self.path.parent / "RESTORED.txt").exists()
                    or db.execute(
                        "SELECT 1 FROM purge_operations WHERE connection_id IS NULL LIMIT 1"
                    ).fetchone()
                    is not None
                    or (
                        db.execute(
                            "SELECT 1 FROM chats WHERE chat_id!=? AND paused=1 LIMIT 1",
                            (self.bot_id,),
                        ).fetchone()
                        is not None
                        and db.execute(
                            "SELECT 1 FROM chats WHERE chat_id!=? AND selected=1 AND paused=0 "
                            "LIMIT 1",
                            (self.bot_id,),
                        ).fetchone()
                        is None
                    )
                )
                db.execute(
                    "INSERT OR IGNORE INTO capture_policy VALUES(1,?,?)",
                    (int(time.time()), int(capture_paused)),
                )
                for scope in db.execute(
                    "SELECT connection_id,selected,paused FROM chats WHERE chat_id=?",
                    (self.bot_id,),
                ).fetchall():
                    if scope["selected"] or not scope["paused"]:
                        self.pause_chat(scope["connection_id"], self.bot_id, deselect=True)
                    else:
                        self._cancel_jobs(scope["connection_id"], self.bot_id)

            self.transaction(bind)
        except BaseException:
            self._close()
            raise

    def transaction(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        db = self.db
        if db.in_transaction:
            raise StorageError("nested_transaction")
        db.execute("BEGIN IMMEDIATE")
        try:
            result = fn(db)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise StorageError("async_transaction_callback")
            db.commit()
            return result
        except BaseException:
            db.rollback()
            raise

    def verify_connection(
        self, connection_id: str, owner_id: int, enabled: bool, checked_at: int
    ) -> bool:
        """Store an independently verified owner connection, outside update receipt work."""
        return self.transaction(
            lambda db: self._verify_connection(connection_id, owner_id, enabled, checked_at)
        )

    def _verify_connection(
        self, connection_id: str, owner_id: int, enabled: bool, checked_at: int
    ) -> bool:
        if owner_id != self.owner_id:
            self.db.execute(
                "UPDATE connections SET enabled=0, checked_at=? WHERE connection_id=?",
                (checked_at, connection_id),
            )
            self._cancel_jobs(connection_id)
            return False
        existing = self.db.execute(
            "SELECT checked_at FROM connections WHERE connection_id=?", (connection_id,)
        ).fetchone()
        if existing and existing["checked_at"] > checked_at:
            return False
        self.db.execute(
            "INSERT INTO connections VALUES(?,?,?,?) ON CONFLICT(connection_id) DO UPDAT"
            "E SET owner_id=excluded.owner_id,enabled=excluded.enabled,checked_at=exclud"
            "ed.checked_at",
            (connection_id, owner_id, int(enabled), checked_at),
        )
        if not enabled:
            self._cancel_jobs(connection_id)
        return bool(enabled)

    def _cancel_jobs(self, connection_id: str, chat_id: int | None = None) -> None:
        clause = "connection_id=?" + (" AND chat_id=?" if chat_id is not None else "")
        params = (connection_id,) if chat_id is None else (connection_id, chat_id)
        self.db.execute(
            f"UPDATE notifications SET state='cancelled' WHERE {clause} "
            "AND state IN ('pending','sending')",
            params,
        )
        self.db.execute(
            f"UPDATE media SET state='cancelled',reservation_bytes=0 WHERE {clause} "
            "AND state IN ('pending','downloading')",
            params,
        )

    def purge_blocked(self, connection_id: str, chat_id: int) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM purge_operations WHERE phase!='complete' AND (connection_id I"
                "S NULL OR (connection_id=? AND chat_id=?)) LIMIT 1",
                (connection_id, chat_id),
            ).fetchone()
            is not None
        )

    def eligible_scope(self, connection_id: str, chat_id: int) -> sqlite3.Row | None:
        if (
            chat_id == self.bot_id
            or self.db.execute("SELECT paused FROM capture_policy WHERE singleton=1").fetchone()[0]
        ):
            return None
        row = self.db.execute(
            "SELECT chats.* FROM chats JOIN connections USING(connection_id) WHERE conne"
            "ction_id=? AND chat_id=? AND selected=1 AND paused=0 AND enabled=1 AND owne"
            "r_id=?",
            (connection_id, chat_id, self.owner_id),
        ).fetchone()
        return row if row and not self.purge_blocked(connection_id, chat_id) else None

    def select_chat(self, connection_id: str, chat_id: int, now: int) -> None:
        """Select a previously observed authorized private chat within a transaction."""
        if chat_id == self.bot_id:
            raise StorageError("own_bot_chat_excluded")
        row = self.db.execute(
            "SELECT * FROM chats JOIN connections USING(connection_id) WHERE connection_"
            "id=? AND chat_id=? AND owner_id=? AND enabled=1",
            (connection_id, chat_id, self.owner_id),
        ).fetchone()
        if row is None:
            raise StorageError("unknown_or_disabled_chat")
        if self.purge_blocked(connection_id, chat_id):
            raise StorageError("purge_incomplete")
        if not row["selected"] or row["paused"]:
            self.db.execute(
                "UPDATE chats SET selected=1,paused=0,"
                "capture_start=MAX(COALESCE(capture_start,0),?),generation=generation+1 "
                "WHERE connection_id=? AND chat_id=?",
                (now, connection_id, chat_id),
            )

    def pause_chat(self, connection_id: str, chat_id: int, *, deselect: bool = False) -> None:
        self.db.execute(
            "UPDATE chats SET selected=CASE WHEN ? THEN 0 ELSE selected END,paused=1,gen"
            "eration=generation+1 WHERE connection_id=? AND chat_id=?",
            (int(deselect), connection_id, chat_id),
        )
        self._cancel_jobs(connection_id, chat_id)

    def resume_chat(self, connection_id: str, chat_id: int, now: int) -> None:
        # Telegram timestamps have second precision; exclude the entire pre-resume second.
        self.select_chat(connection_id, chat_id, now + 1)

    def resume_all(self, now: int) -> int:
        """Explicitly start a new capture boundary after a global pause or restore."""
        if self.db.execute(
            "SELECT 1 FROM purge_operations WHERE phase!='complete' LIMIT 1"
        ).fetchone():
            raise StorageError("purge_incomplete")
        capture_start = now + 1
        scopes = self.db.execute(
            "SELECT connection_id,chat_id FROM chats JOIN connections USING(connection_id) "
            "WHERE owner_id=? AND enabled=1 AND chat_id!=?",
            (self.owner_id, self.bot_id),
        ).fetchall()
        for scope in scopes:
            self._cancel_jobs(scope["connection_id"], scope["chat_id"])
            self.db.execute(
                "UPDATE chats SET selected=1,paused=0,"
                "capture_start=MAX(COALESCE(capture_start,0),?),generation=generation+1 "
                "WHERE connection_id=? AND chat_id=?",
                (capture_start, *scope),
            )
        self.db.execute(
            "UPDATE capture_policy SET capture_since=?,paused=0 WHERE singleton=1",
            (capture_start,),
        )
        return len(scopes)

    def update_settings(self, **changes: Any) -> None:
        allowed = {"retention_days", "notification_mode", "media_enabled", "notification_chat_id"}
        if not changes or changes.keys() - allowed:
            raise StorageError("invalid_settings")
        if "retention_days" in changes and (
            type(changes["retention_days"]) is not int or not 0 <= changes["retention_days"] <= 3650
        ):
            raise StorageError("invalid_retention")
        if "notification_mode" in changes and changes["notification_mode"] not in (
            "off",
            "event_only",
            "full_text",
        ):
            raise StorageError("invalid_notification_mode")
        if "media_enabled" in changes and type(changes["media_enabled"]) is not bool:
            raise StorageError("invalid_media_preference")
        if "notification_chat_id" in changes and changes["notification_chat_id"] != self.owner_id:
            raise StorageError("invalid_notification_destination")
        self.db.execute(
            "UPDATE settings SET " + ",".join(f"{key}=?" for key in changes) + " WHERE singleton=1",
            tuple(changes.values()),
        )
        if changes.get("notification_mode") == "off":
            self.db.execute(
                "UPDATE notifications SET state='cancelled' WHERE state IN ('pending','sending')"
            )
        if changes.get("media_enabled") is False:
            self.db.execute(
                "UPDATE media SET state='cancelled',reservation_bytes=0 WHERE state IN ('pen"
                "ding','downloading')"
            )

    def apply(
        self,
        event: Any,
        now: int,
        command: Callable[["Storage", ControlEvent, int], Any] | None = None,
        *,
        verified_connection: ConnectionEvent | None = None,
    ) -> ApplyResult:
        """Commit one normalized event and its receipt, or roll back both.

        ``command(store, event, now)`` executes atomically for authorized controls;
        its return value is ephemeral and never stored in the receipt. A verified
        connection supplies fresh state without changing the original receipt identity.
        """

        if verified_connection is not None and (
            not isinstance(event, ConnectionEvent)
            or verified_connection.connection_id != event.connection_id
            or verified_connection.update_id != event.update_id
        ):
            raise StorageError("verified_connection_identity_mismatch")

        def commit(db: sqlite3.Connection) -> ApplyResult:
            identity = event.identity()
            receipt = db.execute(
                "SELECT identity,event_type,outcome,reason FROM receipts "
                "WHERE bot_id=? AND update_id=?",
                (self.bot_id, event.update_id),
            ).fetchone()
            if receipt:
                if receipt["identity"] != identity:
                    legacy_connection = (
                        verified_connection is not None
                        and isinstance(event, ConnectionEvent)
                        and event.owner_id == self.owner_id
                        and receipt["event_type"] == "IgnoredEvent"
                        and receipt["outcome"] == "ignored"
                        and receipt["reason"] == "unsupported_event"
                        and receipt["identity"]
                        == IgnoredEvent(event.update_id, "connection_verified").identity()
                        and db.execute(
                            "SELECT 1 FROM connections WHERE connection_id=? AND owner_id=?",
                            (event.connection_id, self.owner_id),
                        ).fetchone()
                        is not None
                    )
                    if not legacy_connection:
                        raise IdentityConflict("update_identity_conflict")
                    # Only the old prototype's exact marker is upgraded, after verification.
                    db.execute(
                        "UPDATE receipts SET identity=?,event_type='ConnectionEvent' "
                        "WHERE bot_id=? AND update_id=?",
                        (identity, self.bot_id, event.update_id),
                    )
                return ApplyResult("duplicate")
            result = self._apply_event(verified_connection or event, now, command)
            db.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?,?,?)",
                (
                    self.bot_id,
                    event.update_id,
                    type(event).__name__,
                    identity,
                    now,
                    result.outcome,
                    result.reason,
                ),
            )
            return result

        return self.transaction(commit)

    def _apply_event(
        self, event: Any, now: int, command: Callable[["Storage", ControlEvent, int], Any] | None
    ) -> ApplyResult:
        if isinstance(event, IgnoredEvent):
            return ApplyResult("ignored", "unsupported_event")
        if isinstance(event, ConnectionEvent):
            enabled = self._verify_connection(
                event.connection_id, event.owner_id, event.enabled, event.checked_at
            )
            return ApplyResult(
                "applied" if enabled else "ignored", None if enabled else "connection_unavailable"
            )
        if isinstance(event, ControlEvent):
            if (
                event.sender_id != self.owner_id
                or event.chat_id != self.owner_id
                or event.chat_type != "private"
                or event.business_connection_id is not None
            ):
                return ApplyResult("ignored", "unauthorized_control")
            if command is None:
                return ApplyResult("ignored", "unsupported_command")
            result = command(self, event, now)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise StorageError("async_command_callback")
            return ApplyResult("applied", command_result=result)
        if not isinstance(event, (MessageEvent, DeletionEvent)):
            raise StorageError("unsupported_normalized_event")
        if event.chat_id == self.bot_id:
            return ApplyResult("ignored", "own_bot_chat_excluded")
        connection = self.db.execute(
            "SELECT * FROM connections WHERE connection_id=? AND enabled=1 AND owner_id=?",
            (event.connection_id, self.owner_id),
        ).fetchone()
        if connection is None:
            return ApplyResult("ignored", "connection_unavailable")
        if isinstance(event, MessageEvent) and event.chat_type != "private":
            return ApplyResult("ignored", "nonprivate_chat")
        if isinstance(event, MessageEvent) and event.edited and event.sender_id == self.owner_id:
            return ApplyResult("ignored", "owner_edit_excluded")
        policy = self.db.execute("SELECT * FROM capture_policy WHERE singleton=1").fetchone()
        if policy["paused"] or self.purge_blocked(event.connection_id, event.chat_id):
            return ApplyResult("ignored", "scope_inactive")
        settings = self.db.execute("SELECT * FROM settings WHERE singleton=1").fetchone()
        capture_allowed = (
            event.created_at >= policy["capture_since"]
            and (
                settings["retention_days"] == 0
                or event.created_at >= now - settings["retention_days"] * 86400
            )
            if isinstance(event, MessageEvent)
            else now >= policy["capture_since"]
        )
        if isinstance(event, MessageEvent) or capture_allowed:
            self.db.execute(
                "INSERT INTO chats(connection_id,chat_id,observed_at) VALUES(?,?,?) ON CONFLICT"
                "(connection_id,chat_id) DO UPDATE SET observed_at=excluded.observed_at",
                (event.connection_id, event.chat_id, now),
            )
        if capture_allowed:
            self.db.execute(
                "UPDATE chats SET selected=1,"
                "capture_start=MAX(COALESCE(capture_start,0),?),generation=generation+1 "
                "WHERE connection_id=? AND chat_id=? AND selected=0 AND paused=0",
                (policy["capture_since"], event.connection_id, event.chat_id),
            )
        scope = self.eligible_scope(event.connection_id, event.chat_id)
        if scope is None:
            return ApplyResult("ignored", "scope_inactive")
        if event.chat_label:
            self.db.execute(
                "UPDATE chats SET display_name=? WHERE connection_id=? AND chat_id=?",
                (event.chat_label, event.connection_id, event.chat_id),
            )
        if isinstance(event, DeletionEvent):
            self._delete(event, scope, now)
        else:
            if event.created_at < scope["capture_start"] or (
                settings["retention_days"] > 0
                and event.created_at < now - settings["retention_days"] * 86400
            ):
                return ApplyResult("ignored", "outside_capture_window")
            self._message(event, scope, settings, now)
        return ApplyResult("applied")

    def _message(
        self, event: MessageEvent, scope: sqlite3.Row, settings: sqlite3.Row, now: int
    ) -> None:
        key = (event.connection_id, event.chat_id, event.message_id)
        old = self.db.execute(
            "SELECT * FROM messages WHERE connection_id=? AND chat_id=? AND message_id=?", key
        ).fetchone()
        if (
            not event.edited
            and self.db.execute(
                "SELECT 1 FROM revisions WHERE connection_id=? AND chat_id=? AND message_id="
                "? AND kind='new'",
                key,
            ).fetchone()
        ):
            return
        self.db.execute(
            "INSERT INTO messages(connection_id,chat_id,message_id,created_at,first_seen"
            "_at,original_missing,sender_id) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(connection_id,chat_id"
            ",message_id) DO UPDATE SET created_at=COALESCE(messages.created_at,excluded"
            ".created_at),original_missing=MIN(messages.original_missing,excluded.origin"
            "al_missing),sender_id=COALESCE(messages.sender_id,excluded.sender_id)",
            (*key, event.created_at, now, int(event.edited), event.sender_id),
        )
        revision_id = self.db.execute(
            "INSERT INTO revisions(connection_id,chat_id,message_id,update_id,source_at,"
            "kind,text,caption,media_group_id) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                *key,
                event.update_id,
                event.source_at,
                "edit" if event.edited else "new",
                event.text,
                event.caption,
                event.media_group_id,
            ),
        ).lastrowid
        assert revision_id is not None
        if (
            old is None
            or old["current_source_at"] is None
            or event.source_at >= old["current_source_at"]
        ):
            self.db.execute(
                "UPDATE messages SET current_revision_id=?,current_source_at=?,current_order"
                "=? WHERE connection_id=? AND chat_id=? AND message_id=?",
                (revision_id, event.source_at, revision_id, *key),
            )
        self._media_rows(revision_id, key, scope, settings, now, event.media, urgent=0)
        self._captured(event, scope, settings, now)
        if event.edited and (old is None or old["deleted_at"] is None):
            self._notify(event, scope, "edit", revision_id, now)

    def _media_rows(
        self,
        revision_id: int,
        key: tuple[str, int, int],
        scope: sqlite3.Row,
        settings: sqlite3.Row,
        now: int,
        media: tuple[Any, ...],
        *,
        urgent: int,
    ) -> None:
        for index, attachment in enumerate(media):
            if attachment.kind not in (
                "photo",
                "video",
                "video_note",
                "voice",
                "document",
                "sticker",
            ) or (attachment.expected_size is not None and attachment.expected_size < 0):
                raise StorageError("invalid_media_metadata")
            pending = self.db.execute(
                "SELECT count(*) FROM media WHERE state IN ('pending','downloading')"
            ).fetchone()[0]
            state = (
                "disabled"
                if not settings["media_enabled"]
                else "oversize"
                if attachment.expected_size is not None
                and attachment.expected_size > self.max_file_bytes
                else "queue_full"
                if pending >= self.max_media_jobs
                else "pending"
            )
            self.db.execute(
                "INSERT INTO media(revision_id,attachment_index,connection_id,chat_id,messag"
                "e_id,generation,kind,file_id,file_unique_id,original_name,mime_type,expecte"
                "d_size,state,next_attempt_at,urgent) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    revision_id,
                    index,
                    *key,
                    scope["generation"],
                    attachment.kind,
                    attachment.file_id,
                    attachment.file_unique_id,
                    attachment.original_name,
                    attachment.mime_type,
                    attachment.expected_size,
                    state,
                    now,
                    urgent,
                ),
            )

    def _captured(
        self, event: MessageEvent, scope: sqlite3.Row, settings: sqlite3.Row, now: int
    ) -> None:
        """Attach reply re-delivered media to the hidden original; idempotent across replies."""

        # TOS-GRAY: see docs/view-once-capture.md; keep the early returns and dedupe below.
        capture = event.capture
        if capture is None:
            return
        key = (event.connection_id, event.chat_id, capture.message_id)
        if capture.message_id == event.message_id:
            return
        if capture.sender_id == self.owner_id:
            return  # only media sent to the owner; own outgoing copies stay stripped
        if self.db.execute(
            "SELECT 1 FROM media WHERE connection_id=? AND chat_id=? AND message_id=?"
            " AND state IN ('pending','downloading','ready','disabled','oversize') LIMIT 1",
            key,
        ).fetchone():
            return
        if (
            self.db.execute(
                "SELECT 1 FROM messages WHERE connection_id=? AND chat_id=? AND message_id=?", key
            ).fetchone()
            is None
        ):
            if capture.created_at < scope["capture_start"]:
                return
            self.db.execute(
                "INSERT INTO messages(connection_id,chat_id,message_id,created_at,first_seen"
                "_at,original_missing,sender_id) VALUES(?,?,?,?,?,0,?)",
                (*key, capture.created_at, now, capture.sender_id),
            )
        current = self.db.execute(
            "SELECT m.current_source_at,r.caption FROM messages m LEFT JOIN revisions r "
            "ON r.id=m.current_revision_id WHERE m.connection_id=? AND m.chat_id=?"
            " AND m.message_id=?",
            key,
        ).fetchone()
        revision_id = self.db.execute(
            "INSERT INTO revisions(connection_id,chat_id,message_id,update_id,source_at,kind"
            ",text,caption,media_group_id) VALUES(?,?,?,?,?,'new',NULL,?,NULL)",
            (*key, event.update_id, capture.created_at, capture.caption or current["caption"]),
        ).lastrowid
        assert revision_id is not None
        if (
            current["current_source_at"] is None
            or capture.created_at >= current["current_source_at"]
        ):
            self.db.execute(
                "UPDATE messages SET current_revision_id=?,current_source_at=?,current_order"
                "=? WHERE connection_id=? AND chat_id=? AND message_id=?",
                (revision_id, capture.created_at, revision_id, *key),
            )
        self._media_rows(revision_id, key, scope, settings, now, capture.media, urgent=1)
        self._notify(event, scope, "view_once", revision_id, now, capture.message_id)

    def _delete(self, event: DeletionEvent, scope: sqlite3.Row, now: int) -> None:
        for message_id in dict.fromkeys(event.message_ids):
            key = (event.connection_id, event.chat_id, message_id)
            old = self.db.execute(
                "SELECT * FROM messages WHERE connection_id=? AND chat_id=? AND message_id=?", key
            ).fetchone()
            self.db.execute(
                "INSERT INTO messages(connection_id,chat_id,message_id,first_seen_at,deleted"
                "_at,original_missing) VALUES(?,?,?,?,?,1) ON CONFLICT(connection_id,chat_id"
                ",message_id) DO UPDATE SET deleted_at=COALESCE(messages.deleted_at,excluded"
                ".deleted_at)",
                (*key, now, now),
            )
            if (
                old is not None
                and old["deleted_at"] is None
                and old["current_revision_id"] is not None
                and (
                    old["sender_id"] != self.owner_id
                    or self.db.execute("SELECT notify_own_deletions FROM settings").fetchone()[0]
                )
            ):
                self._notify(event, scope, "delete", old["current_revision_id"], now, message_id)

    def _notify(
        self,
        event: Any,
        scope: sqlite3.Row,
        kind: str,
        revision_id: int,
        now: int,
        message_id: int | None = None,
    ) -> None:
        settings = self.db.execute("SELECT * FROM settings").fetchone()
        if settings["notification_mode"] == "off" or settings["notification_chat_id"] is None:
            return
        pending = self.db.execute(
            "SELECT count(*) FROM notifications WHERE state IN ('pending','sending')"
        ).fetchone()[0]
        if pending >= self.max_notification_jobs:
            self.db.execute("UPDATE settings SET missed_notifications=missed_notifications+1")
            return
        self.db.execute(
            "INSERT INTO notifications(connection_id,chat_id,message_id,revision_id,kind"
            ",update_id,generation,mode_ceiling,next_attempt_at,created_at) VALUES(?,?,?"
            ",?,?,?,?,?,?,?)",
            (
                event.connection_id,
                event.chat_id,
                message_id if message_id is not None else event.message_id,
                revision_id,
                kind,
                event.update_id,
                scope["generation"],
                settings["notification_mode"],
                now,
                now,
            ),
        )

    def get_revision(self, connection_id: str, chat_id: int, message_id: int) -> sqlite3.Row | None:
        return cast(
            sqlite3.Row | None,
            self.db.execute(
                "SELECT revisions.* FROM messages JOIN revisions ON revisions.id=messages.cu"
                "rrent_revision_id WHERE messages.connection_id=? AND messages.chat_id=? AND"
                " messages.message_id=?",
                (connection_id, chat_id, message_id),
            ).fetchone(),
        )

    def stats(self) -> dict[str, Any]:
        result = {
            name: self.db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            for name in ("messages", "revisions", "chats", "receipts")
        }
        result.update(
            {
                "pending_notifications": self.db.execute(
                    "SELECT count(*) FROM notifications WHERE state IN ('pending','sending')"
                ).fetchone()[0],
                "pending_media": self.db.execute(
                    "SELECT count(*) FROM media WHERE state IN ('pending','downloading')"
                ).fetchone()[0],
                "reservation_bytes": self.db.execute(
                    "SELECT COALESCE(sum(reservation_bytes),0) FROM media"
                ).fetchone()[0],
                "pending_cleanup": self.db.execute(
                    "SELECT count(*) FROM file_cleanup WHERE state!='done'"
                ).fetchone()[0],
                "missed_notifications": self.db.execute(
                    "SELECT missed_notifications FROM settings"
                ).fetchone()[0],
            }
        )
        return result
