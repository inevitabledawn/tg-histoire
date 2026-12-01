# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Owner commands executed inside the update transaction."""

from dataclasses import replace

from histoire.access import is_owner_control
from histoire.archive import ArchiveDocument, archive_command
from histoire.config import Config
from histoire.events import ControlEvent
from histoire.maintenance import confirm_purge, request_purge
from histoire.quota import usage
from histoire.settings_menu import TITLES, SettingsMenu, settings_menu, valid_value
from histoire.storage import Storage, StorageError


def handle_command(
    storage: Storage, event: ControlEvent, now: int, *, config: Config | None = None
) -> str | ArchiveDocument | SettingsMenu:
    if not is_owner_control(event, storage.owner_id):
        return "Недоступно."
    db = storage.db
    if event.callback_data is not None:
        if event.callback_data.startswith("settings:"):
            parts = event.callback_data.split(":")
            if (
                len(event.callback_data.encode()) > 64
                or not event.callback_id
                or event.source_message_id is None
                or event.source_message_id <= 0
                or len(parts) not in (4, 5)
                or parts[1] != str(storage.owner_id)
            ):
                return "Недействительная кнопка. Откройте /settings."
            if len(parts) == 4 and parts[2] == "view" and parts[3] in ("home", *TITLES):
                return settings_menu(storage, parts[3])
            if len(parts) == 5 and valid_value(parts[3], parts[4]):
                action, section, value = parts[2:]
                if action == "confirm" and section == "retention" and value != "forever":
                    return settings_menu(storage, section, confirm=value)
                if action == "set":
                    handle_command(
                        storage,
                        replace(
                            event,
                            callback_data=None,
                            callback_id=None,
                            text=f"/settings {section} {value}",
                        ),
                        now,
                        config=config,
                    )
                    return settings_menu(storage, section)
            return "Недействительная кнопка. Откройте /settings."
        if not event.callback_data.startswith("purge:"):
            return "Недействительное подтверждение."
        operation = confirm_purge(db, event.callback_data[6:], storage.owner_id, now)
        return (
            "Очистка начата. Захват приостановлен; завершение смотрите в /status."
            if operation
            else "Подтверждение недействительно или истекло."
        )
    parts = (event.text or "").split()
    if not parts:
        return ""
    command = parts[0].split("@")[0]
    args = parts[1:]
    if command in ("/search", "/history", "/export"):
        return archive_command(storage, command, args, now)
    if command == "/start":
        db.execute("UPDATE settings SET notification_chat_id=?", (storage.owner_id,))
        paused = db.execute("SELECT paused FROM capture_policy").fetchone()[0]
        capture = (
            "Захват на паузе. Возобновить: /chats resume all. "
            if paused
            else "Доступные личные чаты архивируются автоматически. "
        )
        return (
            "l’histoire готов. "
            + capture
            + "Справка: /search /history /export /settings /status /storage /purge."
        )
    if command == "/status":
        counts = {
            table: db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
            for table in ("messages", "revisions")
        }
        paused = db.execute("SELECT COUNT(*) FROM chats WHERE selected=1 AND paused=1").fetchone()[
            0
        ]
        purge = db.execute(
            "SELECT COUNT(*) FROM purge_operations WHERE phase!='complete'"
        ).fetchone()[0]
        failed = db.execute("SELECT COUNT(*) FROM notifications WHERE state='failed'").fetchone()[0]
        capture_paused = db.execute("SELECT paused FROM capture_policy").fetchone()[0]
        capture = "на паузе" if capture_paused else "автоматически"
        return (
            f"Захват: {capture}. "
            f"Архив: {counts['messages']}; версии: {counts['revisions']}. "
            f"Чатов на паузе: {paused}; очисток: {purge}; ошибок доставки: {failed}."
        )
    if command in ("/settings", "/menu"):
        if args:
            try:
                if (
                    len(args) == 2
                    and args[0] == "notifications"
                    and args[1] in ("off", "event_only", "full_text")
                ):
                    db.execute("UPDATE settings SET notification_mode=?", (args[1],))
                    if args[1] == "off":
                        db.execute(
                            "UPDATE notifications SET state='cancelled' "
                            "WHERE state IN ('pending','sending')"
                        )
                elif len(args) == 2 and args[0] == "own_deletions" and args[1] in ("on", "off"):
                    db.execute("UPDATE settings SET notify_own_deletions=?", (args[1] == "on",))
                    if args[1] == "off":
                        db.execute(
                            "UPDATE notifications SET state='cancelled' "
                            "WHERE kind='delete' AND state IN ('pending','sending') "
                            "AND EXISTS (SELECT 1 FROM messages m WHERE "
                            "m.connection_id=notifications.connection_id AND "
                            "m.chat_id=notifications.chat_id AND "
                            "m.message_id=notifications.message_id AND m.sender_id=?)",
                            (storage.owner_id,),
                        )
                elif len(args) == 2 and args[0] == "media" and args[1] in ("on", "off"):
                    db.execute("UPDATE settings SET media_enabled=?", (args[1] == "on",))
                    if args[1] == "off":
                        db.execute(
                            "UPDATE media SET state='cancelled',reservation_bytes=0 "
                            "WHERE state IN ('pending','downloading')"
                        )
                elif len(args) == 2 and args[0] == "retention":
                    days = 0 if args[1] == "forever" else int(args[1])
                    if not 0 <= days <= 3650:
                        return "Неверная настройка."
                    storage.update_settings(retention_days=days)
                else:
                    return "Неверная настройка."
            except (ValueError, OverflowError):
                return "Неверная настройка."
        return settings_menu(storage)
    if command == "/chats":
        if args:
            try:
                if args == ["resume", "all"]:
                    storage.resume_all(now)
                elif len(args) == 3 and args[0] in ("pause", "resume"):
                    chat = int(args[2])
                    if args[0] == "pause":
                        storage.pause_chat(args[1], chat)
                    else:
                        storage.resume_chat(args[1], chat, now)
                else:
                    return "/chats pause|resume CONNECTION CHAT_ID или /chats resume all"
            except (ValueError, OverflowError, StorageError):
                return "Чат недоступен или очистка не завершена."
        rows = db.execute(
            "SELECT connection_id,chat_id,selected,paused FROM chats "
            "ORDER BY observed_at DESC LIMIT 30"
        ).fetchall()
        lines = [
            f"{r[0]} {r[1]}: "
            + ("пауза" if r[3] else "захват" if r[2] else "ожидает нового сообщения")
            for r in rows
        ]
        return (
            "Доступные личные чаты подключаются автоматически.\n"
            + ("\n".join(lines) or "Сообщений из чатов ещё не было.")
            + "\n/chats pause|resume CONNECTION CHAT_ID\n"
            "После общей очистки: /chats resume all"
        )
    if command == "/purge":
        if args and args[0] == "confirm" and len(args) == 2:
            operation_id = confirm_purge(db, args[1], storage.owner_id, now)
            return (
                "Очистка начата; захват на паузе. /status"
                if operation_id
                else "Подтверждение недействительно или истекло."
            )
        try:
            if args == ["all"]:
                nonce = request_purge(db, storage.owner_id, now)
            elif len(args) == 2:
                nonce = request_purge(db, storage.owner_id, now, args[0], int(args[1]))
            else:
                return "/purge all или /purge CONNECTION CHAT_ID"
        except (ValueError, OverflowError):
            return "Неизвестная область очистки."
        return (
            (
                "Область: весь локальный архив.\n"
                if args == ["all"]
                else f"Область: подключение {args[0]}, чат {args[1]}.\n"
            )
            + "Удалить выбранный архив? Захват останется на паузе. Сохраняются настройки, "
            "идентичность, выбранные чаты и краткосрочные receipts. Копии и уже отправленные "
            "уведомления не удаляются. В течение 5 минут:\n/purge confirm " + nonce
        )
    if command == "/storage":
        rows = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(reservation_bytes),0),"
            "COALESCE(SUM(actual_size),0) FROM media"
        ).fetchone()
        cleanup = db.execute("SELECT COUNT(*) FROM file_cleanup WHERE state!='done'").fetchone()[0]
        report = (
            f"Медиа: {rows[0]}; резерв: {rows[1]} байт; сохранено: {rows[2]} байт; "
            f"удалений ожидает: {cleanup}."
        )
        if config is not None:
            reservations = db.execute(
                "SELECT relative_path,reservation_bytes FROM media WHERE reservation_bytes>0"
            ).fetchall()
            try:
                current = usage(config, reservations)
                report += (
                    f"\nИспользовано: {current.physical_bytes}; "
                    f"оставшийся резерв: {current.reserved_bytes}; "
                    f"лимит: {config.total_budget_bytes}; свободно: {current.free_bytes} байт."
                )
            except (OSError, RuntimeError):
                report += "\nУчёт файлов недоступен. Проверьте локальный status."
        return report
    return ""
