# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import json
import tempfile
from pathlib import Path

import pytest

from histoire.fleet_prototype.control import FleetError, Registry, Supervisor, call


def registry_file(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(("personal", "second"), 1):
        (root / f"{name}.token").write_text(f"{index}:" + "x" * 35)
        (root / f"{name}.toml").write_text(
            f'owner_id = {index}\ntoken_file = "{name}.token"\ndata_dir = "{name}-data"\n'
        )
    path = root / "fleet.toml"
    path.write_text(
        'state_dir = "control"\n'
        '[[instances]]\nid = "personal"\nlabel = "Personal"\nconfig = "personal.toml"\n'
        '[[instances]]\nid = "second"\nlabel = "Second"\nconfig = "second.toml"\n'
    )
    return path


def test_registry_rejects_shared_identity_and_nested_archives(tmp_path: Path) -> None:
    path = registry_file(tmp_path)
    assert len(Registry.load(path).instances) == 2
    config = tmp_path / "second.toml"
    original = config.read_text()
    for bad in (
        original.replace("owner_id = 2", "owner_id = 1"),
        original.replace("second-data", "personal-data/nested"),
        original.replace("second.token", "personal.token"),
    ):
        config.write_text(bad)
        with pytest.raises(FleetError):
            Registry.load(path)


def test_protocol_rejects_unknown_actions_and_paths(tmp_path: Path) -> None:
    async def run() -> None:
        supervisor = Supervisor(Registry.load(registry_file(tmp_path)))
        for request in (
            {"action": "exec", "instance": "personal"},
            {"action": "start", "instance": "../personal"},
            {"action": "status", "path": "/etc/passwd"},
        ):
            with pytest.raises(FleetError):
                await supervisor.dispatch(request)
        result = await supervisor.dispatch({"action": "status"})
        assert len(result["instances"]) == 2
        assert str(tmp_path) not in json.dumps(result)
        assert "token" not in json.dumps(result)

    asyncio.run(run())


def test_unix_protocol_limits_and_shutdown(tmp_path: Path) -> None:
    async def run() -> None:
        supervisor = Supervisor(Registry.load(registry_file(tmp_path)))
        supervisor.socket = Path(short) / "control.sock"
        async with supervisor.serve():
            result = await call(supervisor.socket, "status")
            assert len(result["instances"]) == 2
            assert supervisor.socket.stat().st_mode & 0o777 == 0o600
            reader, writer = await asyncio.open_unix_connection(supervisor.socket)
            writer.write(b"x" * 1024 + b"\n")
            await writer.drain()
            response = json.loads(await reader.readline())
            assert response == {"ok": False, "error": "invalid_request"}
            writer.close()
            await writer.wait_closed()
        assert not supervisor.socket.exists()

    with tempfile.TemporaryDirectory(prefix="hf-", dir="/tmp") as short:
        asyncio.run(run())


def test_two_real_processes_are_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from histoire.fleet_prototype import control

    worker = tmp_path / "synthetic_worker.py"
    worker.write_text("""
import asyncio, signal, sys, time
from pathlib import Path
from histoire.config import load_config
from histoire.storage import Storage
from histoire.runtime import write_health
async def main():
    config=load_config(Path(sys.argv[1]))
    stop=asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT,stop.set)
    async with Storage(config.data_dir/'archive.db',config.owner_id,config.owner_id+100):
        try:
            while not stop.is_set():
                write_health(config.data_dir, {'state':'running','last_poll_at':int(time.time())})
                try: await asyncio.wait_for(stop.wait(),0.1)
                except TimeoutError: pass
        finally: write_health(config.data_dir,{'state':'stopped'})
asyncio.run(main())
""")
    real_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        assert args[:4] == (sys.executable, "-m", "histoire", "run")
        assert args[4] == "--config"
        return await real_spawn(sys.executable, str(worker), args[5], **kwargs)

    monkeypatch.setattr(control.asyncio, "create_subprocess_exec", spawn)

    async def run() -> None:
        supervisor = Supervisor(Registry.load(registry_file(tmp_path / "registry")))
        supervisor.socket = Path(short) / "control.sock"
        async with supervisor.serve():
            await call(supervisor.socket, "start", "personal")
            await call(supervisor.socket, "start", "second")
            for _ in range(100):
                result = await call(supervisor.socket, "status")
                if all(i["state"] == "running" for i in result["instances"]):
                    break
                await asyncio.sleep(0.05)
            else:
                pytest.fail("Synthetic workers did not become healthy")
            second = supervisor.children["second"]
            first = supervisor.children["personal"]
            await call(supervisor.socket, "start", "personal")
            assert supervisor.children["personal"] is first
            await call(supervisor.socket, "restart", "personal")
            assert first.returncode is not None
            assert supervisor.children["personal"].pid != first.pid
            assert second.returncode is None
            await call(supervisor.socket, "stop", "personal")
            assert second.returncode is None
            assert (await call(supervisor.socket, "status"))["instances"][0]["state"] == "stopped"
        assert second.returncode is not None
        print(
            "Two real synthetic workers: start, idempotency, restart, stop and shutdown verified."
        )

    with tempfile.TemporaryDirectory(prefix="hf-", dir="/tmp") as short:
        asyncio.run(run())


def test_head_denies_foreign_group_business_and_replayed_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from aiogram import Bot
    from aiogram.types import CallbackQuery, Chat, Message, Update, User

    from histoire.fleet_prototype import head as module

    async def run() -> None:
        calls = []

        async def rpc(socket, action, instance=None):
            calls.append((action, instance))
            return {"instances": []}

        monkeypatch.setattr(module, "call", rpc)
        monkeypatch.setattr(Bot, "__call__", AsyncMock(return_value=True))
        bot = Bot("123:" + "x" * 35)
        head = module.Head(1, Path("/unused"))
        dispatcher = head.dispatcher()

        def message(chat_id=1, sender_id=1, chat_type="private", business=None):
            return Message(
                message_id=1,
                date=datetime.now(UTC),
                chat=Chat(id=chat_id, type=chat_type),
                from_user=User(id=sender_id, is_bot=False, first_name="Synthetic"),
                text="/accounts",
                business_connection_id=business,
            )

        async def click(data, sender=1, msg=None):
            await dispatcher.feed_update(
                bot,
                Update(
                    update_id=2,
                    callback_query=CallbackQuery(
                        id="test",
                        from_user=User(id=sender, is_bot=False, first_name="Synthetic"),
                        chat_instance="test",
                        message=msg or message(),
                        data=data,
                    ),
                ),
            )

        try:
            for msg in (
                message(sender_id=2),
                message(chat_id=-1, chat_type="group"),
                message(business="foreign"),
            ):
                await dispatcher.feed_update(bot, Update(update_id=1, message=msg))
            await click("start:personal", sender=2)
            await click("start:personal", msg=message(chat_id=-1, chat_type="group"))
            assert calls == []
            await click("restart:personal")
            assert calls == []
            nonce = next(iter(head.pending))
            await click("confirm:" + nonce, sender=2)
            assert nonce in head.pending
            await click("confirm:" + nonce)
            await click("confirm:" + nonce)
            assert calls == [("restart", "personal")]
            await click("stop:second")
            nonce = next(iter(head.pending))
            action, instance, _ = head.pending[nonce]
            head.pending[nonce] = (action, instance, 0)
            await click("confirm:" + nonce)
            assert calls == [("restart", "personal")]
            await click("start:../../etc")
            assert calls == [("restart", "personal")]
        finally:
            await bot.session.close()

    asyncio.run(run())


def test_configuration_changes_and_unmanaged_process_lock_are_rejected(tmp_path: Path) -> None:
    from histoire.filesystem import FilesystemError, installation_lock

    async def run() -> None:
        registry = Registry.load(registry_file(tmp_path))
        supervisor = Supervisor(registry)
        instance = registry.instances[0]
        with installation_lock(instance.config.data_dir), pytest.raises(FilesystemError):
            await supervisor.start(instance)
        assert not supervisor.children
        instance.path.write_text(instance.path.read_text().replace("owner_id = 1", "owner_id = 3"))
        with pytest.raises(FleetError):
            await supervisor.start(instance)
        assert not supervisor.children

    asyncio.run(run())
