"""Single-process lifecycle and serialization of external actions with purge."""

import asyncio
import json
import os
import signal
import time
from pathlib import Path
from typing import Any

from histoire.access import ConnectionCache, is_owner_control
from histoire.archive import ArchiveDocument
from histoire.commands import handle_command
from histoire.config import Config, read_token
from histoire.events import ConnectionEvent, ControlEvent, DeletionEvent, Event, MessageEvent
from histoire.maintenance import cleanup_files, purge_batch, retention_batch
from histoire.media import MediaWorker
from histoire.notifications import NotificationWorker
from histoire.storage import Storage
from histoire.telegram import AiogramTransport, PollEngine, TelegramFailure


def write_health(directory: Path, values: dict[str, Any]) -> None:
    temporary = directory / ".health.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump({**values, "updated_at": int(time.time())}, stream)
    os.replace(temporary, directory / "health.json")


async def run(config: Config) -> None:
    transport = AiogramTransport(read_token(config), config.poll_batch_size)
    store: Storage | None = None
    tasks: list[asyncio.Task[Any]] = []
    try:
        me = await transport.get_me()
        await transport.validate_polling()
        store = await Storage(
            config.data_dir / "archive.db",
            config.owner_id,
            me.id,
            default_retention_days=config.retention_days,
            default_notification_mode=config.notification_mode,
            default_media_enabled=config.media_enabled,
            max_media_jobs=config.max_media_jobs,
            max_notification_jobs=config.max_notification_jobs,
            max_file_bytes=config.max_file_bytes,
        ).open()
        db = store
        cache = ConnectionCache(transport, config.owner_id, config.connection_cache_seconds)
        ids = await db.call(
            lambda: [r[0] for r in db.db.execute("SELECT connection_id FROM connections")]
        )
        for info in await cache.refresh(ids, int(time.time())):
            await db.call(
                db.verify_connection, info.id, info.owner_id, info.enabled, info.checked_at
            )
        barrier = asyncio.Lock()
        wake = asyncio.Event()

        media = MediaWorker(db, transport, cache, barrier, config)
        await media.recover()
        retention_due = 0

        async def maintain() -> None:
            nonlocal retention_due
            async with barrier:
                now = int(time.time())
                await db.call(db.transaction, lambda sql: cleanup_files(sql, config.data_dir, now))
                await db.call(db.transaction, purge_batch)
                if now >= retention_due:
                    removed = await db.call(db.transaction, lambda sql: retention_batch(sql, now))
                    retention_due = now if removed == 100 else now + 3600

        # No external work starts until crash-recovered cleanup has advanced.
        await maintain()

        async def apply(event: Event, now: int) -> object:
            async with barrier:
                now = int(time.time())
                if isinstance(event, (MessageEvent, DeletionEvent)):
                    await cache.authorize(event.connection_id, now)
                    now = int(time.time())
                    info = cache.cached(event.connection_id)
                    if info is not None:
                        await db.call(
                            db.verify_connection,
                            info.id,
                            info.owner_id,
                            info.enabled,
                            info.checked_at,
                        )
                archive_verified_at: int | None = None
                command_name = (
                    (event.text or "").split(maxsplit=1)[0].split("@")[0]
                    if isinstance(event, ControlEvent) and (event.text or "").strip()
                    else ""
                )
                if (
                    isinstance(event, ControlEvent)
                    and is_owner_control(event, config.owner_id)
                    and command_name in ("/search", "/history", "/export")
                ):
                    connection_ids = await db.call(
                        lambda: [
                            r[0] for r in db.db.execute("SELECT connection_id FROM connections")
                        ]
                    )
                    archive_verified_at = now
                    for info in await cache.refresh(connection_ids, now):
                        await db.call(
                            db.verify_connection,
                            info.id,
                            info.owner_id,
                            info.enabled,
                            info.checked_at,
                        )
                    now = int(time.time())

                def archive_access_expired() -> bool:
                    return (
                        archive_verified_at is not None
                        and time.time() - archive_verified_at >= config.connection_cache_seconds
                    )

                expired_reply = "Проверка доступа устарела; повторите запрос архива."
                result = await db.call(
                    db.apply,
                    event,
                    now,
                    command=lambda store, event, now: (
                        expired_reply
                        if archive_access_expired()
                        else handle_command(store, event, now, config=config)
                    ),
                )
                if isinstance(event, ConnectionEvent):
                    cache.invalidate(event.connection_id)
                if isinstance(event, MessageEvent) and event.capture is not None:
                    # TOS-GRAY: wake the media worker now, not on the next tick.
                    wake.set()
                reply = expired_reply if archive_access_expired() else result.command_result
                if reply:
                    # Commit before delivery; hold the purge barrier until disclosure finishes.
                    try:
                        if isinstance(reply, ArchiveDocument):
                            document = reply
                            await transport.send_document(
                                config.owner_id, document.filename, document.data, document.caption
                            )
                        else:
                            await transport.send_text(config.owner_id, reply)
                    except TelegramFailure:
                        pass
            return result

        async def preflight() -> None:
            while reason := await media.pressure():
                engine.pause_reason = reason
                await asyncio.sleep(1)

        engine = PollEngine(transport, apply, cache, before_apply=preflight)
        notifications = NotificationWorker(db, transport, cache, barrier)
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stopped.set)

        async def background() -> None:
            while not stopped.is_set():
                await maintain()
                await notifications.run_once(int(time.time()))
                await media.run_once(int(time.time()))
                try:
                    await asyncio.wait_for(wake.wait(), 1)
                except TimeoutError:
                    pass
                wake.clear()

        async def heartbeat() -> None:
            while not stopped.is_set():
                write_health(
                    config.data_dir,
                    {
                        "state": "running",
                        "pause_reason": engine.pause_reason,
                        "last_poll_at": engine.last_poll_at,
                        "last_commit_at": engine.last_commit_at,
                    },
                )
                await asyncio.sleep(1)

        tasks = [
            asyncio.create_task(engine.run()),
            asyncio.create_task(background()),
            asyncio.create_task(heartbeat()),
            asyncio.create_task(stopped.wait()),
        ]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        if tasks:
            for sig in (signal.SIGINT, signal.SIGTERM):
                asyncio.get_running_loop().remove_signal_handler(sig)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if store is not None:
            await store.close()
        await transport.close()
        write_health(config.data_dir, {"state": "stopped", "pause_reason": "runtime_stopped"})
