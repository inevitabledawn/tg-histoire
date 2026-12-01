# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import sqlite3
import time
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pytest
from aiogram.types import Update

from histoire.access import ConnectionInfo
from histoire.config import Config, ConfigError, load_multi_config
from histoire.events import ConnectionEvent, MessageEvent
from histoire.multi import AccountRouter
from histoire.runtime import account_runtime, run_accounts
from histoire.telegram import TelegramFailure


@pytest.mark.parametrize("owners", ["[]", "[true]", "[1, 1]", "[0]", '["1"]', "[[1]]"])
def test_multi_config_rejects_invalid_allowlist(tmp_path, owners):
    path = tmp_path / "multi.toml"
    path.write_text(f'token_file="token"\ndata_dir="data"\nowner_ids={owners}\n')
    with pytest.raises(ConfigError):
        load_multi_config(path)


def test_multi_config_paths_and_shared_limits(tmp_path):
    path = tmp_path / "multi.toml"
    path.write_text('token_file="token"\ndata_dir="data"\nowner_ids=[1,2]\nretention_days=7\n')
    root, configs = load_multi_config(path)
    assert root == tmp_path / "data"
    assert [c.data_dir for c in configs] == [root / "accounts/1", root / "accounts/2"]
    assert all(c.retention_days == 7 and c.token_file == tmp_path / "token" for c in configs)
    path.write_text(path.read_text() + "owner_id=3\n")
    with pytest.raises(ConfigError):
        load_multi_config(path)


@pytest.mark.parametrize("owners", [(1, 2), (1, 2, 3)])
def test_one_poller_isolates_accounts_and_replays(tmp_path, monkeypatch, owners):
    now = int(time.time())
    updates = []

    def command(owner, text, **extra):
        updates.append(
            Update.model_validate(
                {
                    "update_id": len(updates) + 1,
                    "message": {
                        "message_id": len(updates) + 1,
                        "date": now + 1,
                        "chat": {"id": owner, "type": "private"},
                        "from": {"id": owner, "is_bot": False, "first_name": "Test"},
                        "text": text,
                        **extra,
                    },
                }
            )
        )

    for owner in owners:
        command(owner, "/start")
        for edited in (False, True):
            updates.append(
                Update.model_validate(
                    {
                        "update_id": len(updates) + 1,
                        "edited_business_message" if edited else "business_message": {
                            "message_id": 77,
                            "date": now + 1,
                            "edit_date": now + 2 if edited else None,
                            "chat": {"id": 50, "type": "private"},
                            "from": {"id": 50, "is_bot": False, "first_name": "Peer"},
                            "text": f"PRIVATE_{owner}" + (" edited" if edited else " original"),
                            "business_connection_id": f"c{owner}",
                        },
                    }
                )
            )
        updates.append(
            Update.model_validate(
                {
                    "update_id": len(updates) + 1,
                    "deleted_business_messages": {
                        "business_connection_id": f"c{owner}",
                        "chat": {"id": 50, "type": "private"},
                        "message_ids": [77],
                    },
                }
            )
        )
        for text in ("/search PRIVATE", "/history 1", "/export"):
            command(owner, text)
    command(4, "/export")
    command(1, "/export", chat={"id": 2, "type": "private"})
    command(1, "/export", business_connection_id="c2")

    sent = []
    documents = []
    instances = []

    class Fake:
        def __init__(self, *args):
            self.polled = False
            instances.append(self)

        async def get_me(self):
            return SimpleNamespace(id=99)

        async def validate_polling(self):
            pass

        async def get_business_connection(self, connection_id):
            return ConnectionInfo(connection_id, int(connection_id[1:]), True, now)

        async def get_updates(self, offset):
            if not self.polled:
                self.polled = True
                assert offset is None
                return updates
            assert offset == len(updates) + 1
            if len(instances) == 1:
                async with asyncio.timeout(5):
                    while not all(
                        any(cid == owner and "Сообщение удалено" in text for cid, text in sent)
                        for owner in owners
                    ):
                        await asyncio.sleep(0.01)
            raise TelegramFailure("test_shutdown")

        async def send_text(self, chat_id, text):
            assert chat_id in owners
            assert all(f"PRIVATE_{other}" not in text for other in owners if other != chat_id)
            sent.append((chat_id, text))

        async def send_document(self, chat_id, filename, data, caption):
            assert chat_id in owners
            assert f"PRIVATE_{chat_id}".encode() in data
            assert all(
                f"PRIVATE_{other}".encode() not in data for other in owners if other != chat_id
            )
            documents.append(chat_id)

        async def close(self):
            pass

    monkeypatch.setattr("histoire.runtime.AiogramTransport", Fake)
    monkeypatch.setattr("histoire.runtime.read_token", lambda config: "unused")
    configs = [
        Config(
            tmp_path / "token",
            owner,
            tmp_path / str(owner),
            notification_mode="full_text",
            free_space_reserve_bytes=1,
        )
        for owner in owners
    ]
    for _ in range(2):
        with pytest.raises(TelegramFailure, match="test_shutdown"):
            asyncio.run(run_accounts(configs))
        for config in configs:
            with sqlite3.connect(config.data_dir / "archive.db") as db:
                assert db.execute("SELECT text FROM revisions ORDER BY id").fetchall() == [
                    (f"PRIVATE_{config.owner_id} original",),
                    (f"PRIVATE_{config.owner_id} edited",),
                ]
                assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 7
                assert (
                    db.execute(
                        "SELECT COUNT(*) FROM messages WHERE deleted_at IS NOT NULL"
                    ).fetchone()[0]
                    == 1
                )
    assert documents == list(owners)
    assert len(instances) == 2  # Exactly one transport per run, not per account.


def test_connection_reassignment_revocation_and_forged_event_fail_closed(tmp_path):
    now = int(time.time())

    class Fake:
        owner = 1
        enabled = True

        async def get_business_connection(self, connection_id):
            return ConnectionInfo(connection_id, self.owner, self.enabled, now)

        async def send_text(self, *args):
            pass

        async def send_document(self, *args):
            pass

    transport = Fake()
    configs = [
        Config(tmp_path / "token", owner, tmp_path / str(owner), free_space_reserve_bytes=1)
        for owner in (1, 2)
    ]

    async def scenario(restart):
        router = AccountRouter(transport, 60)
        async with AsyncExitStack() as stack:
            accounts = [
                await stack.enter_async_context(account_runtime(c, transport, 99, router))
                for c in configs
            ]
            await router.register(accounts)
            if not restart:
                await router.apply(
                    MessageEvent(1, "c", 50, 77, now + 1, now + 1, text="first"), now
                )
            transport.owner = 2
            # Even a connection update claiming the old owner and enabled state cannot
            # overwrite the independently verified revocation/owner mismatch.
            await router.apply(ConnectionEvent(2, "c", 1, True, now), now)
            await router.apply(MessageEvent(3, "c", 50, 78, now + 1, now + 1, text="leak"), now)
            for account in accounts:
                rows = await account.store.call(
                    lambda db=account.store: db.db.execute("SELECT text FROM revisions").fetchall()
                )
                assert [r[0] for r in rows] == (["first"] if account.config.owner_id == 1 else [])
            assert not await accounts[0].cache.authorize("c", now)
            assert not await accounts[1].cache.authorize("c", now)

    asyncio.run(scenario(False))
    asyncio.run(scenario(True))


def test_media_and_purge_confirmation_stay_in_their_account(tmp_path):
    from aiogram.types import File

    from histoire.events import ControlEvent, MediaAttachment

    now = int(time.time())
    replies = []

    class Fake:
        async def get_business_connection(self, connection_id):
            return ConnectionInfo(connection_id, int(connection_id[1:]), True, now)

        async def get_file(self, file_id):
            return File(file_id=file_id, file_unique_id=file_id, file_size=1, file_path=file_id)

        async def stream_file(self, path):
            yield path.encode()

        async def send_text(self, chat_id, text):
            replies.append((chat_id, text))

    async def scenario():
        transport = Fake()
        router = AccountRouter(transport, 60)
        async with AsyncExitStack() as stack:
            accounts = [
                await stack.enter_async_context(
                    account_runtime(
                        Config(
                            tmp_path / "token",
                            owner,
                            tmp_path / str(owner),
                            media_enabled=True,
                            free_space_reserve_bytes=1,
                        ),
                        transport,
                        99,
                        router,
                    )
                )
                for owner in (1, 2)
            ]
            await router.register(accounts)
            for owner in (1, 2):
                await router.apply(
                    MessageEvent(
                        owner,
                        f"c{owner}",
                        50,
                        77,
                        now + 1,
                        now + 1,
                        media=(MediaAttachment("document", str(owner), expected_size=1),),
                    ),
                    now,
                )
            for account in accounts:
                await account.media.run_once(now)
                files = list((account.config.data_dir / "media").iterdir())
                assert len(files) == 1
                assert files[0].read_bytes() == str(account.config.owner_id).encode()
            await router.apply(ControlEvent(3, 1, 1, "private", text="/purge all"), now)
            nonce = replies[-1][1].split("/purge confirm ")[1]
            await router.apply(
                ControlEvent(4, 2, 2, "private", text="/purge confirm " + nonce), now
            )
            await router.apply(
                ControlEvent(5, 2, 2, "private", callback_data="purge:" + nonce), now
            )
            for account in accounts:
                count = await account.store.call(
                    lambda db=account.store: db.db.execute(
                        "SELECT COUNT(*) FROM purge_operations"
                    ).fetchone()[0]
                )
                assert count == 0
            await router.apply(
                ControlEvent(6, 1, 1, "private", text="/purge confirm " + nonce), now
            )
            for account in accounts:
                count = await account.store.call(
                    lambda db=account.store: db.db.execute(
                        "SELECT COUNT(*) FROM purge_operations"
                    ).fetchone()[0]
                )
                assert count == (1 if account.config.owner_id == 1 else 0)

    asyncio.run(scenario())


def test_worker_refresh_invalidates_polling_and_account_caches(tmp_path):
    now = int(time.time())

    class Fake:
        enabled = True

        async def get_business_connection(self, connection_id):
            return ConnectionInfo(connection_id, 1, self.enabled, now)

    async def scenario():
        transport = Fake()
        router = AccountRouter(transport, 60)
        config = Config(tmp_path / "token", 1, tmp_path, free_space_reserve_bytes=1)
        async with account_runtime(config, transport, 99, router) as account:
            await router.register([account])
            assert await router.authorize("c", now)
            assert await account.cache.authorize("c", now)
            transport.enabled = False
            await router.get_business_connection("c")
            assert router.routes.cached("c") is None
            assert account.cache.cached("c") is None
            await router.apply(MessageEvent(1, "c", 50, 77, now + 1, now + 1, text="blocked"), now)
            count = await account.store.call(
                lambda: account.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            )
            assert count == 0

    asyncio.run(scenario())
