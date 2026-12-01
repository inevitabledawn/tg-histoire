"""Offline reproductions against the audited working tree; synthetic identities only."""

import asyncio
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path

from histoire.access import AccessError, ConnectionInfo, ConnectionUnavailable
from histoire.config import Config
from histoire.events import ConnectionEvent, MessageEvent
from histoire.multi import AccountRouter
from histoire.runtime import account_runtime
from histoire.storage import IdentityConflict


class Missing:
    async def get_business_connection(self, connection_id):
        raise ConnectionUnavailable("connection_unavailable")


class Present:
    async def get_business_connection(self, connection_id):
        return ConnectionInfo(connection_id, 1, True, int(time.time()))


async def main():
    # No record exists locally for a connection Telegram no longer exposes.
    router = AccountRouter(Missing(), 60)
    try:
        await router.apply(
            MessageEvent(1, "gone", 50, 77, 1, 1, text="synthetic"), int(time.time())
        )
    except AccessError as e:
        assert str(e) == "invalid_connection_response"
        print("AUDIT-01 confirmed: unavailable unbound connection raises uncaught AccessError")
    else:
        raise AssertionError("AUDIT-01 no longer reproduces")
    # Replay a connection receipt across the supported 1 -> 2 account transition.
    with tempfile.TemporaryDirectory(prefix="histoire-audit-") as temporary:
        root = Path(temporary)
        transport = Present()
        configs = [
            Config(root / "unused-token", owner, root / str(owner), free_space_reserve_bytes=1)
            for owner in (1, 2)
        ]
        event = ConnectionEvent(10, "bound", 1, True, int(time.time()))
        async with account_runtime(configs[0], transport, 99) as one:
            await one.apply(event, int(time.time()))
        async with AsyncExitStack() as stack:
            router = AccountRouter(transport, 60)
            accounts = [
                await stack.enter_async_context(account_runtime(c, transport, 99, router))
                for c in configs
            ]
            await router.register(accounts)
            try:
                await router.apply(event, int(time.time()))
            except IdentityConflict as e:
                assert str(e) == "update_identity_conflict"
                print(
                    "AUDIT-02 confirmed: replay after adding second account raises IdentityConflict"
                )
            else:
                raise AssertionError("AUDIT-02 no longer reproduces")


asyncio.run(main())
