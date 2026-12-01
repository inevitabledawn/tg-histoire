# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Local allowlisted process supervisor. The socket never exposes archive content."""

import asyncio
import json
import os
import re
import signal
import stat
import sys
import tomllib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from histoire.__main__ import local_status
from histoire.config import Config, load_config, read_token
from histoire.filesystem import installation_lock


class FleetError(ValueError):
    """Safe error code, never subprocess output or credentials."""


@dataclass(frozen=True)
class Instance:
    id: str
    label: str
    path: Path = field(repr=False)
    config: Config = field(repr=False)
    bot_id: str = field(repr=False)


@dataclass(frozen=True)
class Registry:
    state_dir: Path
    instances: tuple[Instance, ...]

    @classmethod
    def load(cls, path: Path) -> "Registry":
        try:
            data = tomllib.loads(path.read_text())
            if set(data) != {"state_dir", "instances"}:
                raise FleetError("invalid_registry")
            state = (path.parent / data["state_dir"]).resolve()
            rows = data["instances"]
            if not isinstance(rows, list) or not 1 <= len(rows) <= 10:
                raise FleetError("invalid_registry")
            instances = []
            for row in rows:
                if set(row) != {"id", "label", "config"}:
                    raise FleetError("invalid_registry")
                if not isinstance(row["id"], str) or not re.fullmatch(
                    "[a-z][a-z0-9-]{0,23}", row["id"]
                ):
                    raise FleetError("invalid_instance_id")
                if (
                    not isinstance(row["label"], str)
                    or not 1 <= len(row["label"]) <= 40
                    or any(ord(c) < 32 for c in row["label"])
                ):
                    raise FleetError("invalid_label")
                config_path = (path.parent / row["config"]).resolve()
                config = load_config(config_path)
                instances.append(
                    Instance(
                        row["id"],
                        row["label"],
                        config_path,
                        config,
                        read_token(config).split(":", 1)[0],
                    )
                )
            for attr in ("id", "bot_id", "path"):
                if len({getattr(i, attr) for i in instances}) != len(instances):
                    raise FleetError("shared_instance_identity")
            if len({i.config.owner_id for i in instances}) != len(instances):
                raise FleetError("shared_owner_identity")
            roots = [state, *(i.config.data_dir.resolve() for i in instances)]
            for index, root in enumerate(roots):
                for other in roots[index + 1 :]:
                    if root.is_relative_to(other) or other.is_relative_to(root):
                        raise FleetError("overlapping_directories")
                for instance in instances:
                    if instance.path.is_relative_to(
                        root
                    ) or instance.config.token_file.resolve().is_relative_to(root):
                        raise FleetError("credentials_inside_managed_directory")
            return cls(state, tuple(instances))
        except (OSError, ValueError, TypeError, KeyError):
            raise FleetError("invalid_registry_or_shared_resources") from None


class Supervisor:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.socket = registry.state_dir / "control.sock"
        self.children: dict[str, asyncio.subprocess.Process] = {}
        self.lock = asyncio.Lock()
        self.closing = False

    async def snapshot(self, instance: Instance) -> dict[str, Any]:
        child = self.children.get(instance.id)
        values, healthy = await asyncio.to_thread(local_status, instance.config)
        if child is not None and child.returncode is None:
            state = "running" if healthy else "starting_or_unhealthy"
        elif child is not None:
            state = "stopped" if child.returncode in (0, -signal.SIGINT, 130) else "error"
        elif healthy:
            state = "unmanaged"
        else:
            state = "stopped"
        return {
            "id": instance.id,
            "label": instance.label,
            "state": state,
            "usage_bytes": values.get("usage_bytes"),
            "budget_bytes": instance.config.total_budget_bytes,
        }

    async def start(self, instance: Instance) -> None:
        child = self.children.get(instance.id)
        if child is not None and child.returncode is None:
            return
        if load_config(instance.path) != instance.config:
            raise FleetError("configuration_changed_restart_supervisor")
        if read_token(instance.config).split(":", 1)[0] != instance.bot_id:
            raise FleetError("bot_changed_restart_supervisor")
        # Never adopt or signal processes that this supervisor did not create.
        with installation_lock(instance.config.data_dir):
            pass
        self.children[instance.id] = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "histoire",
            "run",
            "--config",
            str(instance.path),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

    async def stop(self, instance: Instance) -> None:
        child = self.children.get(instance.id)
        if child is None or child.returncode is not None:
            return
        try:
            child.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(child.wait(), 15)
            except TimeoutError:
                child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), 5)
                except TimeoutError:
                    child.kill()
                    await child.wait()
        except ProcessLookupError:
            await child.wait()

    async def dispatch(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise FleetError("invalid_request")
        action = request.get("action")
        if action == "status":
            if set(request) != {"action"}:
                raise FleetError("invalid_request")
        elif action in ("start", "stop", "restart"):
            if set(request) != {"action", "instance"} or not isinstance(request["instance"], str):
                raise FleetError("invalid_request")
            if request["instance"] not in {i.id for i in self.registry.instances}:
                raise FleetError("unknown_instance")
        else:
            raise FleetError("invalid_request")
        async with self.lock:
            if self.closing:
                raise FleetError("supervisor_stopping")
            if action != "status":
                instance = next(i for i in self.registry.instances if i.id == request["instance"])
                if action in ("stop", "restart"):
                    await self.stop(instance)
                if action in ("start", "restart"):
                    await self.start(instance)
            return {"instances": [await self.snapshot(i) for i in self.registry.instances]}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), 3)
            if not raw.endswith(b"\n") or len(raw) > 512:
                raise FleetError("invalid_request")
            result = await self.dispatch(json.loads(raw))
            response = {"ok": True, **result}
        except (ValueError, UnicodeError, TimeoutError):
            response = {"ok": False, "error": "invalid_request"}
        except Exception:
            response = {"ok": False, "error": "operation_failed"}
        try:
            writer.write(json.dumps(response).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 3)
        except (ConnectionError, TimeoutError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[None]:
        with installation_lock(self.registry.state_dir):
            if self.socket.exists() or self.socket.is_symlink():
                if not stat.S_ISSOCK(self.socket.lstat().st_mode):
                    raise FleetError("unsafe_socket_path")
                self.socket.unlink()
            server = await asyncio.start_unix_server(self.handle, path=self.socket, limit=512)
            self.socket.chmod(0o600)
            try:
                async with server:
                    yield
            finally:
                self.closing = True
                server.close()
                await server.wait_closed()
                async with self.lock:
                    for instance in self.registry.instances:
                        await self.stop(instance)
                self.socket.unlink(missing_ok=True)


async def call(socket: Path, action: str, instance: str | None = None) -> dict[str, Any]:
    request = {"action": action}
    if instance is not None:
        request["instance"] = instance
    async with asyncio.timeout(35):
        reader, writer = await asyncio.open_unix_connection(socket, limit=16384)
        try:
            writer.write(json.dumps(request).encode() + b"\n")
            await writer.drain()
            response = json.loads(await reader.readline())
            if not isinstance(response, dict) or response.get("ok") is not True:
                raise FleetError("supervisor_rejected_request")
            return response
        finally:
            writer.close()
            await writer.wait_closed()


async def serve(registry: Registry) -> None:
    supervisor = Supervisor(registry)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    async with supervisor.serve():
        await stop.wait()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve").add_argument("--config", required=True, type=Path)
    client = sub.add_parser("ctl")
    client.add_argument("--socket", required=True, type=Path)
    client.add_argument("action", choices=["status", "start", "stop", "restart"])
    client.add_argument("instance", nargs="?")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "serve":
            asyncio.run(serve(Registry.load(args.config)))
        else:
            print(json.dumps(asyncio.run(call(args.socket, args.action, args.instance)), indent=2))
    except Exception:
        parser.exit(1, "fleet: operation_failed; check local configuration and supervisor\n")


if __name__ == "__main__":
    main()
