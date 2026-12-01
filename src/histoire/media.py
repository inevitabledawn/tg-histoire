# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Bounded ordinary-media downloads with durable reservation and crash cleanup."""

import asyncio
import os
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Protocol

from aiogram.types import File

from histoire.access import AccessError, ConnectionCache
from histoire.config import Config
from histoire.filesystem import FilesystemError, private_directory, safe_media_path
from histoire.maintenance import cleanup_files
from histoire.quota import METADATA_HEADROOM, Reservations, pressure
from histoire.storage import Storage
from histoire.telegram import TelegramFailure, TransientTelegramError


class MediaTransport(Protocol):
    async def get_file(self, file_id: str) -> File: ...
    def stream_file(self, file_path: str) -> AsyncIterator[bytes]: ...


class MediaLimit(RuntimeError):
    pass


class MediaWorker:
    def __init__(
        self,
        store: Storage,
        transport: MediaTransport,
        connections: ConnectionCache,
        barrier: asyncio.Lock,
        config: Config,
    ) -> None:
        self.store = store
        self.transport = transport
        self.connections = connections
        self.barrier = barrier
        self.config = config
        self._recovered = False

    def _reservations(self) -> Reservations:
        return [
            (row[0], row[1])
            for row in self.store.db.execute(
                "SELECT relative_path,reservation_bytes FROM media WHERE reservation_bytes>0"
            )
        ]

    async def pressure(self) -> str | None:
        return pressure(self.config, await self.store.call(self._reservations))

    def _queue_cleanup(self, db: sqlite3.Connection, row: Any, relative: str) -> None:
        db.execute(
            "INSERT INTO file_cleanup(path,connection_id,chat_id,next_attempt_at) VALUES(?,?,?,0) "
            "ON CONFLICT(path) DO UPDATE SET state='pending',next_attempt_at=0,error_code=NULL",
            (relative, row["connection_id"] if row else None, row["chat_id"] if row else None),
        )

    def _recover(self) -> None:
        def recover(db: sqlite3.Connection) -> None:
            references: set[str] = set()
            for row in db.execute("SELECT * FROM media WHERE relative_path IS NOT NULL").fetchall():
                relative = row["relative_path"]
                path = safe_media_path(self.config.data_dir, relative)
                if (
                    row["state"] == "ready"
                    and path.is_file()
                    and (row["actual_size"] == path.stat().st_size)
                ):
                    references.add(relative)
                    self._queue_cleanup(db, row, relative + ".0")
                    continue
                self._queue_cleanup(db, row, relative)
                self._queue_cleanup(db, row, relative + ".0")
                state = "pending" if row["state"] in ("pending", "downloading") else row["state"]
                if state == "ready":
                    state = "unavailable"
                db.execute(
                    "UPDATE media SET state=?,relative_path=NULL,reservation_bytes=0,"
                    "actual_size=NULL,next_attempt_at=0,error_code='recovery_required' WHERE id=?",
                    (state, row["id"]),
                )
            for path in (self.config.data_dir / "media").iterdir():
                relative = "media/" + path.name
                safe_media_path(self.config.data_dir, relative)
                if relative not in references:
                    self._queue_cleanup(db, None, relative)

        self.store.transaction(recover)

    async def _cleanup(self, now: int) -> None:
        await self.store.call(
            self.store.transaction, lambda db: cleanup_files(db, self.config.data_dir, now)
        )

    async def recover(self) -> None:
        async with self.barrier:
            private_directory(self.config.data_dir / "media")
            await self.store.call(self._recover)
            await self._cleanup(int(time.time()))
            self._recovered = True

    def _next(self, now: int) -> dict[str, Any] | None:
        # TOS-GRAY: urgent first so view-once media beats its short download window.
        row = self.store.db.execute(
            "SELECT * FROM media WHERE state='pending' AND next_attempt_at<=? "
            "ORDER BY urgent DESC,id LIMIT 1",
            (now,),
        ).fetchone()
        return dict(row) if row else None

    def _valid(self, job_id: int, now: int) -> bool:
        row = self.store.db.execute(
            "SELECT media.*,COALESCE(m.created_at,m.first_seen_at) AS created "
            "FROM media JOIN messages m USING(connection_id,chat_id,message_id) WHERE media.id=?",
            (job_id,),
        ).fetchone()
        if row is None or row["state"] not in ("pending", "downloading"):
            return False
        scope = self.store.eligible_scope(row["connection_id"], row["chat_id"])
        settings = self.store.db.execute("SELECT * FROM settings").fetchone()
        return bool(
            scope
            and scope["generation"] == row["generation"]
            and settings["media_enabled"]
            and (
                settings["retention_days"] == 0
                or row["created"] >= now - settings["retention_days"] * 86400
            )
        )

    def _claim(self, job_id: int, relative: str, reserve: int, now: int) -> bool:
        def claim(db: sqlite3.Connection) -> bool:
            if not self._valid(job_id, now):
                return False
            db.execute(
                "UPDATE media SET state='downloading',relative_path=?,reservation_bytes=?,"
                "attempts=attempts+1,error_code=NULL WHERE id=? AND state='pending'",
                (relative, reserve, job_id),
            )
            return bool(db.execute("SELECT changes()").fetchone()[0] == 1)

        return self.store.transaction(claim)

    def _finish(
        self,
        job_id: int,
        state: str,
        error: str | None,
        now: Callable[[], int],
        actual: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        def finish(db: sqlite3.Connection) -> None:
            checked_at = now()
            row = db.execute(
                "SELECT media.*,c.checked_at AS connection_checked_at FROM media "
                "JOIN connections c USING(connection_id) WHERE media.id=?", (job_id,)
            ).fetchone()
            if row is None:
                return
            final_state = state if row["state"] in ("pending", "downloading") else row["state"]
            error_code: str | None
            if final_state == "ready" and (
                not self._valid(job_id, checked_at)
                or not 0 <= checked_at - row["connection_checked_at"] < self.connections.ttl_seconds
            ):
                final_state, error_code = "cancelled", "policy_changed"
            else:
                error_code = error
            delay = max(min(3600, 2 ** min(row["attempts"], 12)), min(retry_after or 0, 86400))
            if final_state == "pending" and row["attempts"] >= 5:
                final_state, error_code = "failed", "retry_exhausted"
            db.execute(
                "UPDATE media SET state=?,reservation_bytes=0,actual_size=?,error_code=?,"
                "next_attempt_at=? WHERE id=?",
                (
                    final_state,
                    actual if final_state == "ready" else None,
                    error_code,
                    checked_at + int(delay),
                    job_id,
                ),
            )
            if final_state != "ready" and row["relative_path"]:
                self._queue_cleanup(db, row, row["relative_path"])
                self._queue_cleanup(db, row, row["relative_path"] + ".0")

        self.store.transaction(finish)

    async def _refresh_access(self, connection_id: str, now: Callable[[], int]) -> None:
        info = self.connections.cached(connection_id)
        if (
            info is not None
            and info.owner_id == self.store.owner_id
            and info.enabled
            and 0 <= now() - info.checked_at < self.connections.ttl_seconds
        ):
            return
        allowed = await self.connections.authorize(connection_id, now())
        info = self.connections.cached(connection_id)
        if info is not None:
            await self.store.call(
                self.store.verify_connection, info.id, info.owner_id, info.enabled, info.checked_at
            )
        if not allowed or info is None:
            raise MediaLimit("policy_changed")
        if not 0 <= now() - info.checked_at < self.connections.ttl_seconds:
            raise TransientTelegramError()

    async def _download(
        self, row: dict[str, Any], relative: str, reserve: int, current_time: Callable[[], int]
    ) -> int:
        await self._refresh_access(row["connection_id"], current_time)
        remote = await self.transport.get_file(row["file_id"])
        if remote.file_size is not None and remote.file_size > self.config.max_file_bytes:
            raise MediaLimit("oversize")
        if not remote.file_path:
            raise TelegramFailure("telegram_file_unavailable")
        final = safe_media_path(self.config.data_dir, relative)
        temporary = safe_media_path(self.config.data_dir, relative + ".0")
        actual = 0
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            async for chunk in self.transport.stream_file(remote.file_path):
                if not isinstance(chunk, bytes):
                    raise TelegramFailure("invalid_file_stream")
                size = actual + len(chunk)
                if size > self.config.max_file_bytes:
                    raise MediaLimit("oversize")
                await self._refresh_access(row["connection_id"], current_time)
                if not await self.store.call(self._valid, row["id"], current_time()):
                    raise MediaLimit("policy_changed")
                reason = pressure(
                    self.config,
                    await self.store.call(self._reservations),
                    extra_bytes=max(0, size - max(actual, reserve)),
                    metadata_headroom=METADATA_HEADROOM,
                )
                if reason:
                    raise MediaLimit(reason)
                stream.write(chunk)
                stream.flush()
                actual = size
            stream.flush()
            os.fsync(stream.fileno())
        if remote.file_size is not None and actual != remote.file_size:
            raise TelegramFailure("telegram_file_size_mismatch")
        await self._refresh_access(row["connection_id"], current_time)
        if not await self.store.call(self._valid, row["id"], current_time()):
            raise MediaLimit("policy_changed")
        if final.exists():
            raise FilesystemError("media_path_collision")
        os.replace(temporary, final)
        directory_fd = os.open(final.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return actual

    async def run_once(self, now: int) -> bool:
        started = time.monotonic()

        def current_time() -> int:
            return now + int(time.monotonic() - started)

        if not self._recovered:
            await self.recover()
        async with self.barrier:
            row = await self.store.call(self._next, current_time())
            if row is None:
                return False
            try:
                async with asyncio.timeout(55):
                    allowed = await self.connections.authorize(row["connection_id"], current_time())
                    info = self.connections.cached(row["connection_id"])
                    if info is not None:
                        await self.store.call(
                            self.store.verify_connection,
                            info.id,
                            info.owner_id,
                            info.enabled,
                            info.checked_at,
                        )
                    if not allowed or not await self.store.call(
                        self._valid, row["id"], current_time()
                    ):
                        raise MediaLimit("policy_changed")
                    reserve = row["expected_size"]
                    reserve = self.config.max_file_bytes if reserve is None else reserve
                    if reserve > self.config.max_file_bytes:
                        raise MediaLimit("oversize")
                    reason = pressure(
                        self.config, await self.store.call(self._reservations), extra_bytes=reserve
                    )
                    if reason:
                        raise MediaLimit(reason)
                    relative = "media/" + secrets.token_hex(16)
                    if not await self.store.call(
                        self._claim, row["id"], relative, reserve, current_time()
                    ):
                        raise MediaLimit("policy_changed")
                    actual = await self._download(row, relative, reserve, current_time)
                    await self._refresh_access(row["connection_id"], current_time)
                    await self.store.call(
                        self._finish, row["id"], "ready", None, current_time, actual
                    )
            except MediaLimit as error:
                code = str(error)
                state = (
                    "oversize"
                    if code == "oversize"
                    else ("cancelled" if code == "policy_changed" else "skipped")
                )
                await self.store.call(self._finish, row["id"], state, code, current_time)
            except (TransientTelegramError, TimeoutError) as error:
                await self.store.call(
                    self._finish,
                    row["id"],
                    "pending",
                    "download_retry",
                    current_time,
                    retry_after=getattr(error, "retry_after", None),
                )
            except TelegramFailure:
                await self.store.call(
                    self._finish, row["id"], "unavailable", "file_unavailable", current_time
                )
            except AccessError:
                await self.store.call(
                    self._finish, row["id"], "pending", "connection_retry", current_time
                )
            except (OSError, FilesystemError):
                await self.store.call(
                    self._finish, row["id"], "failed", "filesystem_failed", current_time
                )
            await self._cleanup(current_time())
            return True
