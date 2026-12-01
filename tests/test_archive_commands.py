# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
from pathlib import Path

import pytest

from histoire.commands import handle_command
from histoire.events import ControlEvent
from histoire.storage import Storage


@pytest.mark.parametrize("command", ["/search secret", "/history 1", "/export"])
@pytest.mark.parametrize(
    "sender,chat,kind", [(9, 1, "private"), (1, 9, "private"), (1, 1, "group")]
)
def test_archive_commands_require_owner_private_chat(
    tmp_path: Path, command: str, sender: int, chat: int, kind: str
) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            result = await store.call(
                store.apply,
                ControlEvent(1, sender, chat, kind, text=command),
                100,
                command=handle_command,
            )
            assert result.outcome == "ignored"
            assert result.command_result is None

    asyncio.run(scenario())


def test_owner_can_choose_forever_and_return_to_finite_retention(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            for update, value, expected in ((1, "forever", 0), (2, "30", 30)):
                result = await store.call(
                    store.apply,
                    ControlEvent(update, 1, 1, "private", text=f"/settings retention {value}"),
                    100,
                    command=handle_command,
                )
                assert result.outcome == "applied"
                assert (
                    await store.call(
                        lambda: store.db.execute("SELECT retention_days FROM settings").fetchone()[
                            0
                        ]
                    )
                    == expected
                )
                if expected == 0:
                    assert "бессрочно" in result.command_result.text

    asyncio.run(scenario())
