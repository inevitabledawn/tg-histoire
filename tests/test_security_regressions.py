# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Offline regressions for the 2026-11-08 manual audit."""

import asyncio
import time
from contextlib import AsyncExitStack

import pytest
from aiogram.types import Update

from histoire.access import ConnectionInfo, ConnectionUnavailable
from histoire.config import Config
from histoire.events import ConnectionEvent, IgnoredEvent
from histoire.multi import AccountRouter
from histoire.runtime import account_runtime
from histoire.telegram import PollEngine


class Connections:
    enabled = True

    async def get_business_connection(self, connection_id):
        if connection_id == "gone":
            raise ConnectionUnavailable("connection_unavailable")
        return ConnectionInfo(connection_id, 1, self.enabled, int(time.time()))


def configs(root):
    return [
        Config(root / "unused", owner, root / str(owner), free_space_reserve_bytes=1)
        for owner in (1, 2)
    ]


@pytest.mark.parametrize("previously_bound", [False, True])
def test_unavailable_connection_does_not_block_next_account_update(tmp_path, previously_bound):
    now = int(time.time())

    class Transport(Connections):
        async def get_updates(self, offset):
            assert offset is None
            return [
                Update.model_validate(
                    {
                        "update_id": index,
                        "business_message": {
                            "message_id": index,
                            "date": now + 1,
                            "chat": {"id": 50, "type": "private"},
                            "business_connection_id": connection,
                            "text": "synthetic",
                        },
                    }
                )
                for index, connection in ((1, "gone"), (2, "allowed"))
            ]

    async def scenario():
        transport = Transport()
        router = AccountRouter(transport, 60)
        async with AsyncExitStack() as stack:
            accounts = [
                await stack.enter_async_context(account_runtime(c, transport, 99, router))
                for c in configs(tmp_path)
            ]
            if previously_bound:
                await accounts[1].store.call(
                    accounts[1].store.verify_connection, "gone", 2, True, now
                )
            await router.register(accounts)
            engine = PollEngine(transport, router.apply, router)
            assert await engine.process_once() == 2
            assert engine.offset == 3
            assert not await router.authorize("gone", now)
            counts = [
                await a.store.call(
                    lambda db=a.store: db.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
                )
                for a in accounts
            ]
            assert counts == [1, 0]
            if previously_bound:
                enabled = await accounts[1].store.call(
                    lambda: (
                        accounts[1]
                        .store.db.execute(
                            "SELECT enabled FROM connections WHERE connection_id='gone'"
                        )
                        .fetchone()[0]
                    )
                )
                assert enabled == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("first_count,second_count", [(1, 2), (2, 1)])
@pytest.mark.parametrize("legacy", [False, True])
def test_connection_replay_across_account_counts(tmp_path, first_count, second_count, legacy):
    now = int(time.time())
    event = ConnectionEvent(10, "bound", 1, True, now)
    transport = Connections()

    async def phase(count, first):
        router = AccountRouter(transport, 60)
        async with AsyncExitStack() as stack:
            accounts = [
                await stack.enter_async_context(
                    account_runtime(c, transport, 99, router if count > 1 else None)
                )
                for c in configs(tmp_path)[:count]
            ]
            await router.register(accounts)
            db = accounts[0].store
            if first and legacy:
                # Existing single-owner receipts are canonical; the old multi prototype
                # recorded a generic ignored event for the same connection update.
                await db.call(db.verify_connection, "bound", 1, True, now)
                old = IgnoredEvent(10, "connection_verified") if count > 1 else event
                await db.call(db.apply, old, now)
            else:
                apply = router.apply if count > 1 else accounts[0].apply
                result = await apply(event, now)
                assert result.outcome == ("applied" if first else "duplicate")
            if not first:
                row = await db.call(
                    lambda: tuple(
                        db.db.execute(
                            "SELECT identity,event_type FROM receipts WHERE update_id=10"
                        ).fetchone()
                    )
                )
                assert row == (event.identity(), "ConnectionEvent")
                enabled = await db.call(
                    lambda: db.db.execute(
                        "SELECT enabled FROM connections WHERE connection_id='bound'"
                    ).fetchone()[0]
                )
                assert enabled == 0  # A stale replay cannot undo the fresh revocation.

    async def scenario():
        await phase(first_count, True)
        transport.enabled = False
        await phase(second_count, False)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "old", [IgnoredEvent(10, "unsupported_update"), ConnectionEvent(10, "different", 1, True, 1)]
)
def test_unrelated_receipt_conflicts_are_not_migrated(tmp_path, old):
    from histoire.storage import IdentityConflict

    async def scenario():
        async with account_runtime(configs(tmp_path)[0], Connections(), 99) as account:
            await account.store.call(account.store.apply, old, int(time.time()))
            with pytest.raises(IdentityConflict, match="update_identity_conflict"):
                await account.apply(ConnectionEvent(10, "bound", 1, True, 1), int(time.time()))
            identity = await account.store.call(
                lambda: account.store.db.execute(
                    "SELECT identity FROM receipts WHERE update_id=10"
                ).fetchone()[0]
            )
            assert identity == old.identity()

    asyncio.run(scenario())


def test_verified_state_cannot_be_attached_to_another_connection(tmp_path):
    from histoire.storage import StorageError

    async def scenario():
        async with account_runtime(configs(tmp_path)[0], Connections(), 99) as account:
            with pytest.raises(StorageError, match="verified_connection_identity_mismatch"):
                await account.store.call(
                    account.store.apply,
                    ConnectionEvent(1, "original", 1, True, 1),
                    1,
                    verified_connection=ConnectionEvent(1, "other", 1, True, 1),
                )
            count = await account.store.call(
                lambda: account.store.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
            )
            assert count == 0

    asyncio.run(scenario())
