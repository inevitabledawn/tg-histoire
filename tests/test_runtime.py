# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram.types import Update

from histoire.__main__ import local_status
from histoire.access import ConnectionInfo
from histoire.config import Config
from histoire.runtime import run, write_health
from histoire.telegram import TelegramFailure


@pytest.mark.parametrize(
    "revoke_before_query,expire_during_refresh", [(False, False), (True, False), (False, True)]
)
def test_runtime_fake_transport_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revoke_before_query: bool,
    expire_during_refresh: bool,
) -> None:
    now = int(time.time())
    clock = [now]
    if expire_during_refresh:
        monkeypatch.setattr("histoire.runtime.time.time", lambda: clock[0])

    def message(update: int, text: str, *, business: bool = False, edited: bool = False) -> Update:
        value = {
            "message_id": (76 if update == 2 else 77) if business else update,
            "date": now + 1,
            "chat": {"id": 3 if business else 1, "type": "private"},
            "from": {"id": 3 if business else 1, "is_bot": False, "first_name": "Test"},
            "text": text,
        }
        if business:
            value["business_connection_id"] = "c"
        if edited:
            value["edit_date"] = now + 2
        kind = (
            "edited_business_message" if edited else "business_message" if business else "message"
        )
        return Update.model_validate({"update_id": update, kind: value})

    class Fake:
        def __init__(self, *args: object) -> None:
            self.polled = False
            self.connection_checks = 0
            self.revoked = False
            self.delivered = asyncio.Event()

        async def get_me(self) -> SimpleNamespace:
            return SimpleNamespace(id=2)

        async def validate_polling(self) -> None:
            pass

        async def get_business_connection(self, connection_id: str) -> ConnectionInfo:
            self.connection_checks += 1
            if expire_during_refresh and self.connection_checks > 1:
                clock[0] += 2
            self.revoked = revoke_before_query and self.connection_checks > 1
            return ConnectionInfo(connection_id, 1, not self.revoked, now)

        async def get_updates(self, offset: int | None) -> list[Update]:
            if not self.polled:
                self.polled = True
                assert offset is None
                return [
                    message(1, "/start"),
                    message(2, "first automatic", business=True),
                    message(3, "/chats"),
                    message(4, "original", business=True),
                    message(5, "edited", business=True, edited=True),
                    message(6, "/search original"),
                    message(7, "/history 1"),
                    message(8, "/export"),
                ]
            assert offset == 9
            await asyncio.wait_for(self.delivered.wait(), 5)
            raise TelegramFailure("test_shutdown")

        async def send_text(self, chat_id: int, text: str) -> None:
            assert chat_id == 1
            if expire_during_refresh and "Проверка доступа устарела" in text:
                self.delivered.set()
            if self.revoked:
                assert "original" not in text and "edited" not in text
                self.delivered.set()
            if "l’histoire #" in text or "edit" in text or "измен" in text.lower():
                self.delivered.set()

        async def send_document(
            self, chat_id: int, filename: str, data: bytes, caption: str
        ) -> None:
            assert chat_id == 1
            assert not self.revoked and not expire_during_refresh
            assert filename.endswith(".jsonl")
            assert b"original" in data and b"edited" in data
            assert caption

        async def close(self) -> None:
            pass

    monkeypatch.setattr("histoire.runtime.AiogramTransport", Fake)
    monkeypatch.setattr("histoire.runtime.read_token", lambda config: "unused")
    config = Config(
        tmp_path / "token",
        1,
        tmp_path,
        free_space_reserve_bytes=1,
        connection_cache_seconds=1 if expire_during_refresh else 60,
    )
    with pytest.raises(TelegramFailure, match="test_shutdown"):
        asyncio.run(run(config))
    with sqlite3.connect(tmp_path / "archive.db") as db:
        assert db.execute("SELECT text FROM revisions ORDER BY id").fetchall() == [
            ("first automatic",),
            ("original",),
            ("edited",),
        ]
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 8
    assert json.loads((tmp_path / "health.json").read_text())["state"] == "stopped"
    assert local_status(config)[1] is False


def test_local_health_has_no_token_or_network_dependency(tmp_path: Path) -> None:
    async def initialize() -> None:
        from histoire.storage import Storage

        async with Storage(tmp_path / "archive.db", 1, 2):
            pass

    asyncio.run(initialize())
    config = Config(tmp_path / "does-not-exist", 1, tmp_path, free_space_reserve_bytes=1)
    write_health(tmp_path, {"state": "running", "last_poll_at": int(time.time())})
    assert local_status(config)[1] is True
    write_health(
        tmp_path,
        {"state": "running", "last_poll_at": int(time.time()), "pause_reason": "archive_budget"},
    )
    assert local_status(config)[1] is False


def test_offline_cli_does_not_import_network_stack() -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import histoire.__main__,sys; assert 'aiogram' not in sys.modules; "
            "assert 'aiohttp' not in sys.modules",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_multi_status_checks_every_account_without_token(tmp_path, monkeypatch, capsys):
    from histoire.__main__ import main
    from histoire.storage import Storage

    config = tmp_path / "multi.toml"
    config.write_text(
        'owner_ids=[1,2,3]\ntoken_file="missing"\ndata_dir="data"\nfree_space_reserve_bytes=1\n'
    )

    async def initialize():
        for owner in (1, 2, 3):
            directory = tmp_path / "data" / "accounts" / str(owner)
            async with Storage(directory / "archive.db", owner, 99):
                pass
            write_health(directory, {"state": "running", "last_poll_at": int(time.time())})

    asyncio.run(initialize())
    monkeypatch.setattr("sys.argv", ["histoire", "status-multi", "--config", str(config)])
    assert main() == 0
    assert len(json.loads(capsys.readouterr().out)["accounts"]) == 3
    write_health(tmp_path / "data/accounts/3", {"state": "stopped"})
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["accounts"][2]["state"] == "stopped"
