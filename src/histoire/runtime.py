# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Single-process lifecycle and serialization of external actions with purge."""

import asyncio
import json
import os
import signal
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from histoire.access import ConnectionCache, ConnectionSource, is_owner_control
from histoire.archive import ArchiveDocument
from histoire.commands import handle_command
from histoire.config import Config, read_token
from histoire.events import ConnectionEvent, ControlEvent, DeletionEvent, Event, MessageEvent
from histoire.maintenance import cleanup_files, purge_batch, retention_batch
from histoire.media import MediaWorker
from histoire.notifications import NotificationWorker
from histoire.settings_menu import SettingsMenu
from histoire.storage import Storage
from histoire.telegram import AiogramTransport, PollEngine, TelegramFailure


def write_health(directory: Path, values: dict[str, Any]) -> None:
    temporary = directory / ".health.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump({**values, "updated_at": int(time.time())}, stream)
    os.replace(temporary, directory / "health.json")


@dataclass
class AccountRuntime:
    config: Config
    store: Storage
    cache: ConnectionCache
    media: MediaWorker
    notifications: NotificationWorker
    apply: Callable[[Event, int], Awaitable[object]]
    maintain: Callable[[], Awaitable[None]]
    wake: asyncio.Event

    async def refresh(self) -> None:
        db, cache = self.store, self.cache
        ids = await db.call(
            lambda: [r[0] for r in db.db.execute("SELECT connection_id FROM connections")]
        )
        for info in await cache.refresh(ids, int(time.time())):
            await db.call(
                db.verify_connection, info.id, info.owner_id, info.enabled, info.checked_at
            )


@asynccontextmanager
async def account_runtime(
    config: Config,
    transport: AiogramTransport,
    bot_id: int,
    source: ConnectionSource | None = None,
) -> AsyncIterator[AccountRuntime]:
    store: Storage | None = None
    try:
        store = await Storage(
            config.data_dir / "archive.db",
            config.owner_id,
            bot_id,
            default_retention_days=config.retention_days,
            default_notification_mode=config.notification_mode,
            default_media_enabled=config.media_enabled,
            max_media_jobs=config.max_media_jobs,
            max_notification_jobs=config.max_notification_jobs,
            max_file_bytes=config.max_file_bytes,
        ).open()
        db = store
        cache = ConnectionCache(
            source or transport, config.owner_id, config.connection_cache_seconds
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
                verified_connection: ConnectionEvent | None = None
                if isinstance(event, ConnectionEvent):
                    cache.invalidate(event.connection_id)
                if isinstance(event, (MessageEvent, DeletionEvent, ConnectionEvent)):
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
                        if isinstance(event, ConnectionEvent):
                            verified_connection = ConnectionEvent(
                                event.update_id,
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
                    verified_connection=verified_connection,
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
                if (
                    isinstance(event, ControlEvent)
                    and event.callback_id
                    and is_owner_control(event, config.owner_id)
                ):
                    try:
                        await transport.answer_callback(event.callback_id)
                    except TelegramFailure:
                        pass
                if reply:
                    # Commit before delivery; hold the purge barrier until disclosure finishes.
                    try:
                        if isinstance(reply, SettingsMenu):
                            assert isinstance(event, ControlEvent)
                            await transport.send_settings(
                                config.owner_id,
                                reply,
                                event.source_message_id if event.callback_id else None,
                            )
                        elif isinstance(reply, ArchiveDocument):
                            document = reply
                            await transport.send_document(
                                config.owner_id, document.filename, document.data, document.caption
                            )
                        else:
                            await transport.send_text(config.owner_id, reply)
                    except TelegramFailure:
                        pass
            return result

        yield AccountRuntime(
            config,
            db,
            cache,
            media,
            NotificationWorker(db, transport, cache, barrier),
            apply,
            maintain,
            wake,
        )
    finally:
        if store is not None:
            await store.close()


async def run(config: Config) -> None:
    await run_accounts([config])


async def run_accounts(configs: list[Config]) -> None:
    transport = AiogramTransport(read_token(configs[0]), configs[0].poll_batch_size)
    tasks: list[asyncio.Task[Any]] = []
    accounts: list[AccountRuntime] = []
    try:
        me = await transport.get_me()
        await transport.validate_polling()
        async with AsyncExitStack() as stack:
            from histoire.multi import AccountRouter

            router = AccountRouter(transport, configs[0].connection_cache_seconds)
            for config in configs:
                account = await stack.enter_async_context(
                    account_runtime(config, transport, me.id, router if len(configs) > 1 else None)
                )
                accounts.append(account)
            await router.register(accounts)
            for account in accounts:
                await account.refresh()

            async def apply(event: Event, now: int) -> object:
                if len(accounts) == 1:
                    return await accounts[0].apply(event, now)
                return await router.apply(event, now)

            async def preflight() -> None:
                for account in accounts:
                    while reason := await account.media.pressure():
                        engine.pause_reason = reason
                        await asyncio.sleep(1)

            engine = PollEngine(
                transport,
                apply,
                accounts[0].cache if len(accounts) == 1 else router,
                before_apply=preflight,
            )
            stopped = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, stopped.set)

            async def background(account: AccountRuntime) -> None:
                while not stopped.is_set():
                    await account.maintain()
                    await account.notifications.run_once(int(time.time()))
                    await account.media.run_once(int(time.time()))
                    try:
                        await asyncio.wait_for(account.wake.wait(), 1)
                    except TimeoutError:
                        pass
                    account.wake.clear()

            async def heartbeat() -> None:
                while not stopped.is_set():
                    for account in accounts:
                        write_health(
                            account.config.data_dir,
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
                *(asyncio.create_task(background(account)) for account in accounts),
                asyncio.create_task(heartbeat()),
                asyncio.create_task(stopped.wait()),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for sig in (signal.SIGINT, signal.SIGTERM):
                    loop.remove_signal_handler(sig)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await transport.close()
        for account in accounts:
            write_health(
                account.config.data_dir,
                {
                    "state": "stopped",
                    "pause_reason": "runtime_stopped",
                },
            )
