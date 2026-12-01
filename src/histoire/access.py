# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Owner controls and bounded verification of Telegram business connections."""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Protocol

from histoire.events import ControlEvent


class AccessError(RuntimeError):
    """An invalid connection lookup; contains no transport response."""


class ConnectionUnavailable(AccessError):
    """Telegram no longer exposes this business connection."""


@dataclass(frozen=True, slots=True)
class ConnectionInfo:
    id: str = field(repr=False)
    owner_id: int = field(repr=False)
    enabled: bool
    checked_at: int


class ConnectionSource(Protocol):
    async def get_business_connection(self, connection_id: str) -> ConnectionInfo: ...


def is_owner_control(event: ControlEvent, owner_id: int) -> bool:
    return (
        event.sender_id == owner_id
        and event.chat_id == owner_id
        and event.chat_type == "private"
        and event.business_connection_id is None
    )


class ConnectionCache:
    def __init__(self, transport: ConnectionSource, owner_id: int, ttl_seconds: int = 60) -> None:
        if type(owner_id) is not int or owner_id <= 0 or not 0 < ttl_seconds <= 3600:
            raise AccessError("invalid_connection_cache_configuration")
        self.transport = transport
        self.owner_id = owner_id
        self.ttl_seconds = ttl_seconds
        self._cache: dict[str, ConnectionInfo] = {}
        self._generations: dict[str, int] = {}

    def cached(self, connection_id: str) -> ConnectionInfo | None:
        return self._cache.get(connection_id)

    def invalidate(self, connection_id: str) -> None:
        self._cache.pop(connection_id, None)
        self._generations[connection_id] = self._generations.get(connection_id, 0) + 1

    async def _lookup(self, connection_id: str, now: int) -> ConnectionInfo:
        # Evict before lookup: a failed refresh must never leave stale authorization usable.
        self._cache.pop(connection_id, None)
        generation = self._generations.get(connection_id, 0)
        try:
            info = await self.transport.get_business_connection(connection_id)
        except ConnectionUnavailable:
            if self._generations.get(connection_id, 0) != generation:
                raise AccessError("connection_changed_during_lookup") from None
            # A missing connection may still exist in storage; its jobs must be cancelled.
            info = ConnectionInfo(connection_id, 0, False, now)
            self._cache[connection_id] = info
            return info
        if self._generations.get(connection_id, 0) != generation:
            raise AccessError("connection_changed_during_lookup")
        if (
            info.id != connection_id
            or type(info.owner_id) is not int
            or not 0 < info.owner_id <= 2**63 - 1
            or type(info.enabled) is not bool
        ):
            raise AccessError("invalid_connection_response")
        info = replace(info, checked_at=now)
        self._cache[connection_id] = info
        return info

    async def refresh(self, connection_ids: Iterable[str], now: int) -> list[ConnectionInfo]:
        self._cache.clear()
        result = []
        for connection_id in connection_ids:
            result.append(await self._lookup(connection_id, now))
        return result

    async def authorize(self, connection_id: str, now: int) -> bool:
        info = self.cached(connection_id)
        if info is None or not 0 <= now - info.checked_at < self.ttl_seconds:
            info = await self._lookup(connection_id, now)
        return info.owner_id == self.owner_id and info.enabled
