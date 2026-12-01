# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""One polling bot, explicitly allowed owners, and independent account archives."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from histoire.access import (
    AccessError,
    ConnectionCache,
    ConnectionInfo,
    ConnectionSource,
    ConnectionUnavailable,
    is_owner_control,
)
from histoire.events import ConnectionEvent, ControlEvent, Event, IgnoredEvent

if TYPE_CHECKING:
    from histoire.runtime import AccountRuntime


class AccountRouter:
    def __init__(self, transport: ConnectionSource, ttl: int) -> None:
        self.accounts: dict[int, AccountRuntime] = {}
        self.bindings: dict[str, int] = {}
        self.lookup = ConnectionCache(transport, 1, ttl)
        self.routes = ConnectionCache(self, 1, ttl)
        self.lock = asyncio.Lock()

    async def register(self, accounts: list[AccountRuntime]) -> None:
        self.accounts = {account.config.owner_id: account for account in accounts}
        if len(self.accounts) != len(accounts):
            raise AccessError("duplicate_account")
        for account in accounts:
            db = account.store
            ids = await db.call(
                lambda db=db: [r[0] for r in db.db.execute("SELECT connection_id FROM connections")]
            )
            for connection_id in ids:
                previous = self.bindings.setdefault(connection_id, account.config.owner_id)
                if previous != account.config.owner_id:
                    raise AccessError("connection_bound_to_multiple_accounts")

    async def get_business_connection(self, connection_id: str) -> ConnectionInfo:
        async with self.lock:
            # Reuse response validation; worker refreshes always recheck Telegram.
            info = (await self.lookup.refresh([connection_id], int(time.time())))[0]
            owner = self.bindings.get(connection_id, info.owner_id)
            if owner == 0:
                # Preserve the unavailable result across the outer cache boundary.
                raise ConnectionUnavailable("connection_unavailable")
            if owner != info.owner_id:
                info = ConnectionInfo(connection_id, owner, False, info.checked_at)
            # A worker refresh must also revoke any still-cached polling authorization.
            for cache in (self.routes, *(a.cache for a in self.accounts.values())):
                previous = cache.cached(connection_id)
                if previous is not None and (
                    previous.owner_id != info.owner_id or previous.enabled != info.enabled
                ):
                    cache.invalidate(connection_id)
            account = self.accounts.get(owner)
            if account is not None:
                db = account.store
                # Persist the binding before polling may acknowledge the update.
                await db.call(db.verify_connection, info.id, owner, info.enabled, info.checked_at)
                self.bindings[connection_id] = owner
            return info

    def invalidate(self, connection_id: str) -> None:
        self.routes.invalidate(connection_id)
        for account in self.accounts.values():
            account.cache.invalidate(connection_id)

    async def authorize(self, connection_id: str, now: int) -> bool:
        await self.routes.authorize(connection_id, now)
        info = self.routes.cached(connection_id)
        return info is not None and info.owner_id in self.accounts and info.enabled

    async def apply(self, event: Event, now: int) -> object:
        if isinstance(event, IgnoredEvent):
            return None
        if isinstance(event, ControlEvent):
            account = self.accounts.get(event.sender_id or 0)
            if account is None or not is_owner_control(event, account.config.owner_id):
                return None
            return await account.apply(event, now)
        if isinstance(event, ConnectionEvent):
            self.invalidate(event.connection_id)
        await self.authorize(event.connection_id, now)
        info = self.routes.cached(event.connection_id)
        account = self.accounts.get(info.owner_id) if info is not None else None
        if account is None:
            return None
        return await account.apply(event, now)
