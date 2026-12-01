# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Durable, bounded owner notifications with an at-least-once retry contract."""

import asyncio
import math
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .access import AccessError, ConnectionCache
from .filesystem import FilesystemError, safe_media_path
from .storage import Storage
from .telegram import TelegramFailure, TransientTelegramError


class NotificationTransport(Protocol):
    async def send_text(self, chat_id: int, text: str) -> None: ...
    async def send_media(self, chat_id: int, kind: str, path: Path) -> None: ...


class NotificationWorker:
    def __init__(
        self,
        store: Storage,
        transport: NotificationTransport,
        connections: ConnectionCache,
        barrier: asyncio.Lock,
    ) -> None:
        self.store = store
        self.transport = transport
        self.connections = connections
        self.barrier = barrier
        self._recovered = False

    async def recover(self) -> None:
        """An interrupted send is ambiguous: retry it with the same stable labels."""
        async with self.barrier:
            await self.store.call(
                self.store.transaction,
                lambda db: db.execute(
                    "UPDATE notifications SET state='pending' WHERE state='sending'"
                ),
            )
            self._recovered = True

    def _claim(self, now: int) -> tuple[int, str, int] | None:
        def claim(db: sqlite3.Connection) -> tuple[int, str, int] | None:
            row = db.execute(
                "SELECT id,connection_id,next_part FROM notifications "
                "WHERE state='pending' AND next_attempt_at<=? ORDER BY id LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE notifications SET state='sending',attempts=attempts+1 WHERE id=?",
                (row["id"],),
            )
            return row["id"], row["connection_id"], row["next_part"]

        return self.store.transaction(claim)

    def _finish(self, job_id: int, state: str, *, error: str | None = None) -> None:
        self.store.db.execute(
            "UPDATE notifications SET state=?,error_code=? WHERE id=? AND state='sending'",
            (state, error, job_id),
        )

    def _advance(self, job_id: int, next_part: int) -> None:
        self.store.db.execute(
            "UPDATE notifications SET next_part=? WHERE id=? AND state='sending'",
            (next_part, job_id),
        )

    def _retry(self, job_id: int, now: int, retry_after: float | None = None) -> None:
        db = self.store.db
        row = db.execute("SELECT attempts FROM notifications WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return
        attempts = row["attempts"]
        if attempts >= 10:
            self._finish(job_id, "failed", error="retry_exhausted")
            return
        delay = min(3600, 2 ** min(attempts, 12))
        if retry_after is not None and math.isfinite(retry_after):
            delay = max(delay, min(86400, math.ceil(retry_after)))
        db.execute(
            "UPDATE notifications SET state='pending',next_attempt_at=?,"
            "error_code='retry_required' "
            "WHERE id=? AND state='sending'",
            (now + delay, job_id),
        )

    def _part(self, job_id: int, part: int, now: int) -> tuple[str, str | Path, int | None] | None:
        """Recheck every disclosure against live settings and retained scope/revision."""
        db = self.store.db
        row = db.execute(
            "SELECT n.*,r.text,r.caption,r.source_at,m.sender_id,"
            "COALESCE(m.created_at,m.first_seen_at) AS created "
            "FROM notifications n JOIN messages m USING(connection_id,chat_id,message_id) "
            "JOIN revisions r ON r.id=n.revision_id WHERE n.id=? AND n.state='sending'",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        scope = self.store.eligible_scope(row["connection_id"], row["chat_id"])
        settings = db.execute("SELECT * FROM settings WHERE singleton=1").fetchone()
        if (
            scope is None
            or scope["generation"] != row["generation"]
            or (
                settings["retention_days"] > 0
                and row["created"] < now - settings["retention_days"] * 86400
            )
            or settings["notification_chat_id"] != self.store.owner_id
            or settings["notification_mode"] == "off"
            or (
                row["kind"] == "delete"
                and row["sender_id"] == self.store.owner_id
                and not settings["notify_own_deletions"]
            )
        ):
            self._finish(job_id, "cancelled")
            return None
        full_text = (
            settings["notification_mode"] == "full_text" and row["mode_ceiling"] == "full_text"
        )
        expires_at = (
            row["created"] + settings["retention_days"] * 86400 + 1
            if settings["retention_days"] > 0
            else None
        )
        media = (
            db.execute(
                "SELECT kind,state,relative_path FROM media WHERE revision_id=? "
                "ORDER BY attachment_index",
                (row["revision_id"],),
            ).fetchall()
            if row["kind"] == "view_once" or (full_text and row["kind"] == "delete")
            else []
        )
        if any(item["state"] in ("pending", "downloading") for item in media):
            db.execute(
                "UPDATE notifications SET state='pending',next_attempt_at=?,attempts=attempts-1 "
                "WHERE id=? AND state='sending'",
                (now + 2, job_id),
            )
            return None
        body = "\n".join(value for value in (row["text"], row["caption"]) if value)
        if full_text:
            current = body or "[Без текста или подписи]"
            if row["kind"] == "delete":
                body = "Сохранённое содержимое:\n" + current
            elif row["kind"] == "view_once":
                body = current
            else:
                previous = db.execute(
                    "SELECT text,caption FROM revisions WHERE connection_id=? AND chat_id=? "
                    "AND message_id=? AND (source_at<? OR (source_at=? AND id<?)) "
                    "ORDER BY source_at DESC,id DESC LIMIT 1",
                    (
                        row["connection_id"],
                        row["chat_id"],
                        row["message_id"],
                        row["source_at"],
                        row["source_at"],
                        row["revision_id"],
                    ),
                ).fetchone()
                before = (
                    ("\n".join(value for value in previous if value) or "[Без текста или подписи]")
                    if previous
                    else "[Версия не была сохранена]"
                )
                body = f"{before} → {current}"
        notes: list[str] = []
        if media:
            names = {
                "photo": "фото",
                "video": "видео",
                "video_note": "кружок",
                "voice": "голосовое",
                "document": "файл",
                "sticker": "стикер",
            }
            for item in media:
                status = (
                    "сохранено, отправлю отдельным сообщением"
                    if item["state"] == "ready"
                    else "не сохранено (лимит, отключённое сохранение или ошибка загрузки)"
                )
                notes.append(f"Медиа: {names[item['kind']]} — {status}.")
        if notes:
            body += "\n\n" + "\n\n".join(notes)
        # 1,800 code points leave room below Telegram's UTF-16 limit even for emoji.
        chunks = [body[i : i + 1800] for i in range(0, len(body), 1800)] if full_text else [""]
        chunks = chunks or [""]
        ready = [item for item in media if item["state"] == "ready"]
        if part >= len(chunks):
            attachment_index = part - len(chunks)
            if attachment_index >= len(ready):
                self._finish(job_id, "sent")
                return None
            item = ready[attachment_index]
            try:
                path = safe_media_path(self.store.path.parent, item["relative_path"])
                if not path.is_file():
                    raise FilesystemError("missing_media")
            except (OSError, FilesystemError, TypeError):
                return "text", "⚠️ Сохранённый файл недоступен.", expires_at
            return item["kind"], path, expires_at
        title = {
            "delete": "🗑 Сообщение удалено",
            "view_once": "🔥 Одноразовое вложение сохранено",
        }.get(row["kind"], "✏️ Сообщение изменено")
        label = scope["display_name"] or "Личный чат"
        timestamp = row["source_at"] if row["kind"] == "edit" else row["created_at"]
        event_time = datetime.fromtimestamp(timestamp, UTC).strftime("%d.%m.%Y %H:%M UTC")
        header = f"{title} · {event_time}\nЧат: {label}"
        content = chunks[part] if full_text else "Содержимое скрыто настройками уведомлений."
        if not full_text and row["kind"] == "view_once" and notes:
            # The hidden attachment itself follows; name it so the file is expected.
            content += "\n\n" + "\n\n".join(notes)
        suffix = f"\n\nЧасть {part + 1}/{len(chunks)}" if len(chunks) > 1 else ""
        return "text", f"{header}\n\n{content}{suffix}", expires_at

    async def run_once(self, now: int) -> bool:
        started = time.monotonic()
        if not self._recovered:
            await self.recover()
        async with self.barrier:
            job = await self.store.call(self._claim, now)
        if job is None:
            return False
        job_id, connection_id, part = job
        while True:
            current_time = now + int(time.monotonic() - started)
            async with self.barrier:
                try:
                    async with asyncio.timeout(30):
                        authorized = await self.connections.authorize(connection_id, current_time)
                    info = self.connections.cached(connection_id)
                    if info is not None:
                        await self.store.call(
                            self.store.verify_connection,
                            info.id,
                            info.owner_id,
                            info.enabled,
                            info.checked_at,
                        )
                    if not authorized or info is None:
                        await self.store.call(self._finish, job_id, "cancelled")
                        return True
                    current_time = now + int(time.monotonic() - started)
                    delivery = await self.store.call(self._part, job_id, part, current_time)
                    if delivery is None:
                        return True
                    current_time = now + int(time.monotonic() - started)
                    authorized = await self.connections.authorize(connection_id, current_time)
                    info = self.connections.cached(connection_id)
                    current_time = now + int(time.monotonic() - started)
                    if not authorized or info is None:
                        if info is not None:
                            await self.store.call(
                                self.store.verify_connection,
                                info.id,
                                info.owner_id,
                                info.enabled,
                                info.checked_at,
                            )
                        await self.store.call(self._finish, job_id, "cancelled")
                        return True
                    if not 0 <= current_time - info.checked_at < self.connections.ttl_seconds:
                        await self.store.call(self._retry, job_id, current_time)
                        return True
                    kind, payload, expires_at = delivery
                    if expires_at is not None and current_time >= expires_at:
                        await self.store.call(self._finish, job_id, "cancelled")
                        return True
                    async with asyncio.timeout(30):
                        if kind == "text":
                            assert isinstance(payload, str)
                            await self.transport.send_text(self.store.owner_id, payload)
                        else:
                            assert isinstance(payload, Path)
                            await self.transport.send_media(self.store.owner_id, kind, payload)
                    await self.store.call(self._advance, job_id, part + 1)
                except (TimeoutError, TransientTelegramError) as error:
                    retry_after = (
                        error.retry_after if isinstance(error, TransientTelegramError) else None
                    )
                    await self.store.call(self._retry, job_id, current_time, retry_after)
                    return True
                except (TelegramFailure, AccessError):
                    await self.store.call(self._finish, job_id, "failed", error="delivery_rejected")
                    return True
            part += 1
