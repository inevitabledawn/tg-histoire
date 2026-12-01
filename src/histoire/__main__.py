# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Local operator interface. Errors never print underlying API payloads."""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from histoire.backup import BackupError, create_backup, restore_backup
from histoire.config import Config, ConfigError, load_config, load_multi_config
from histoire.filesystem import FilesystemError, installation_lock, private_directory
from histoire.quota import pressure, usage
from histoire.storage import SUPPORTED_SCHEMA_VERSIONS, StorageError


def local_status(config: Config) -> tuple[dict[str, Any], bool]:
    path = config.data_dir / "archive.db"
    if path.is_symlink() or not path.is_file():
        return {"state": "unavailable", "reason": "database_unavailable"}, False
    try:
        db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            identity = db.execute("SELECT owner_id,schema_version FROM installation").fetchone()
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in SUPPORTED_SCHEMA_VERSIONS or identity != (config.owner_id, version):
                return {"state": "unavailable", "reason": "identity_or_schema_mismatch"}, False
            values: dict[str, Any] = {
                "schema_version": version,
                "capture_paused": bool(
                    db.execute("SELECT paused FROM capture_policy").fetchone()[0]
                )
                if version >= 4
                else None,
                "messages": db.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
                "pending_notifications": db.execute(
                    "SELECT COUNT(*) FROM notifications WHERE state IN ('pending','sending')"
                ).fetchone()[0],
                "failed_notifications": db.execute(
                    "SELECT COUNT(*) FROM notifications WHERE state='failed'"
                ).fetchone()[0],
                "pending_cleanup": db.execute(
                    "SELECT COUNT(*) FROM file_cleanup WHERE state!='done'"
                ).fetchone()[0],
                "active_purges": db.execute(
                    "SELECT COUNT(*) FROM purge_operations WHERE phase!='complete'"
                ).fetchone()[0],
                "reservation_bytes": db.execute(
                    "SELECT COALESCE(SUM(reservation_bytes),0) FROM media"
                ).fetchone()[0],
            }
            reservations = db.execute(
                "SELECT relative_path,reservation_bytes FROM media WHERE reservation_bytes>0"
            ).fetchall()
        finally:
            db.close()
        health_path = config.data_dir / "health.json"
        health = (
            json.loads(health_path.read_text())
            if health_path.is_file() and not health_path.is_symlink()
            else {}
        )
        values.update(
            {k: health.get(k) for k in ("state", "pause_reason", "last_poll_at", "last_commit_at")}
        )
        current = usage(config, reservations)
        values["usage_bytes"] = current.physical_bytes
        values["reserved_remaining_bytes"] = current.reserved_bytes
        values["budget_bytes"] = config.total_budget_bytes
        values["free_bytes"] = current.free_bytes
        values["storage_pressure"] = pressure(config, reservations)
        healthy = (
            health.get("state") == "running"
            and not health.get("pause_reason")
            and time.time() - health.get("updated_at", 0) < 90
            and time.time() - (health.get("last_poll_at") or 0) < 90
            and values["free_bytes"] >= config.free_space_reserve_bytes
            and not values["storage_pressure"]
        )
        return values, healthy
    except (OSError, ValueError, TypeError, sqlite3.Error, FilesystemError):
        return {"state": "unavailable", "reason": "status_read_failed"}, False


def main() -> int:
    parser = argparse.ArgumentParser(prog="histoire")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "run-multi", "status", "status-multi", "backup"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, required=True)
        if name == "backup":
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--recipient")
    restore = commands.add_parser("restore")
    restore.add_argument("--archive", type=Path, required=True)
    restore.add_argument("--destination", type=Path, required=True)
    restore.add_argument("--identity-file", type=Path, required=True)
    restore.add_argument("--max-bytes", type=int, default=1024**3)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "restore":
            restore_backup(
                args.archive, args.destination, args.identity_file, max_bytes=args.max_bytes
            )
            print("Restored; review paused scopes before resuming capture.")
            return 0
        if args.command == "status-multi":
            _, configs = load_multi_config(args.config)
            results = [local_status(config) for config in configs]
            print(json.dumps({"accounts": [status for status, _ in results]}, sort_keys=True))
            return 0 if all(healthy for _, healthy in results) else 1
        if args.command == "run-multi":
            from histoire.runtime import run_accounts

            root, configs = load_multi_config(args.config)
            with ExitStack() as stack:
                stack.enter_context(installation_lock(root))
                if (root / "archive.db").exists():
                    raise ConfigError("Multi-account mode requires a separate data root")
                private_directory(root / "accounts")
                for account_config in configs:
                    stack.enter_context(installation_lock(account_config.data_dir))
                asyncio.run(run_accounts(configs))
            return 0
        config = load_config(args.config)
        if args.command == "status":
            status, healthy = local_status(config)
            print(json.dumps(status, sort_keys=True))
            return 0 if healthy else 1
        if args.command == "backup":
            recipient = args.recipient or config.backup_recipient
            if not recipient:
                parser.error("backup requires --recipient or backup_recipient in TOML")
            create_backup(config, args.output, recipient)
            print("Encrypted backup created.")
            return 0
        from histoire.runtime import run
        from histoire.telegram import TelegramFailure

        try:
            with installation_lock(config.data_dir):
                asyncio.run(run(config))
        except TelegramFailure as error:
            print(f"histoire: {error}", file=sys.stderr)
            return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except (ConfigError, FilesystemError, BackupError, StorageError) as error:
        print(f"histoire: {error}", file=sys.stderr)
        return 1
    except Exception:
        # Never print arbitrary exception strings: API errors can contain token-bearing URLs.
        print(
            "histoire: operation_failed; check configuration, identity, lock, storage and network",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
