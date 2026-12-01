# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Read-only owner archive queries; invoke on the storage thread after owner authorization."""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime

from histoire.storage import Storage

TEXT_PAGE_SIZE = 10
SEARCH_WINDOW_SIZE = 1000
EXPORT_PAGE_SIZE = 100
MAX_EXPORT_BYTES = 1024**2
SQL_PROGRESS_CALLS = 500

_SELECT = """
SELECT r.*,m.created_at,m.first_seen_at,m.deleted_at,m.original_missing,c.display_name
FROM revisions r
JOIN messages m USING(connection_id,chat_id,message_id)
JOIN chats c USING(connection_id,chat_id)
JOIN connections b USING(connection_id)
WHERE b.owner_id=? AND b.enabled=1 AND c.selected=1 AND c.paused=0
AND r.chat_id!=? AND COALESCE(m.created_at,m.first_seen_at)>=?
AND NOT EXISTS (
    SELECT 1 FROM purge_operations p WHERE p.phase!='complete'
    AND (p.connection_id IS NULL OR (p.connection_id=r.connection_id AND p.chat_id=r.chat_id))
)
"""


@dataclass(frozen=True, slots=True)
class ArchiveDocument:
    filename: str
    data: bytes = field(repr=False)
    caption: str
    next_cursor: int | None = None


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _clip(text: str, limit: int) -> str:
    if _units(text) <= limit:
        return text
    return text.encode("utf-16-le")[: (limit - 1) * 2].decode("utf-16-le", errors="ignore") + "…"


def _number(value: str, *, zero: bool = False) -> int:
    if not value.isascii() or not value.isdecimal():
        raise ValueError
    number = int(value)
    if not (0 if zero else 1) <= number < 2**63:
        raise ValueError
    return number


def _utc(timestamp: int) -> str:
    try:
        return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return "время неизвестно"


def _rows(
    storage: Storage,
    cutoff: int,
    where: str,
    parameters: tuple[object, ...],
    *,
    order: str = "r.id",
    limit: int = TEXT_PAGE_SIZE + 1,
) -> list[sqlite3.Row]:
    return storage.db.execute(
        _SELECT + " AND " + where + " ORDER BY " + order + " LIMIT ?",
        (storage.owner_id, storage.bot_id, cutoff, *parameters, limit),
    ).fetchall()


def _entry(row: sqlite3.Row, query: str | None = None) -> str:
    label = _clip(" ".join((row["display_name"] or f"Чат {row['chat_id']}").split()), 60)
    body = "\n".join(value for value in (row["text"], row["caption"]) if value)
    if query and query not in (row["text"] or "").casefold():
        body = row["caption"] or body
    snippet = _clip(" ".join(body.split()) or "[без текста]", 180)
    state = "изменено" if row["kind"] == "edit" else "получено"
    if row["deleted_at"] is not None:
        state += "; удалено"
    return (
        f"Версия {row['id']} · {label} ({row['chat_id']})\n"
        f"{_utc(row['source_at'])} UTC · {state}\n{snippet}"
    )


def _text_page(
    rows: list[sqlite3.Row],
    title: str,
    continuation: str,
    query: str | None = None,
    next_cursor: int | None = None,
) -> str:
    if not rows:
        return (
            title
            + "\nВ этом окне подходящих версий нет.\n"
            + (
                continuation.replace("{cursor}", str(next_cursor), 1)
                if next_cursor is not None
                else "Конец результатов."
            )
        )
    entries: list[str] = []
    result = ""
    for row in rows[:TEXT_PAGE_SIZE]:
        candidate = [*entries, _entry(row, query)]
        cursor = row["id"] if len(rows) > len(candidate) else next_cursor
        footer = (
            continuation.replace("{cursor}", str(cursor), 1)
            if cursor is not None
            else "Конец результатов."
        )
        text = title + "\n\n" + "\n\n".join(candidate) + "\n\n" + footer
        if _units(text) > 3500:
            break
        entries, result = candidate, text
    return result


def _search(storage: Storage, args: list[str], cutoff: int) -> str:
    after = 0
    if args and args[0] == "after":
        if len(args) < 3:
            raise ValueError
        after, args = _number(args[1], zero=True), args[2:]
    query = " ".join(args)
    if not query or _units(query) > 256:
        return "Поиск: /search ТЕКСТ (до 256 символов UTF-16); далее /search after ВЕРСИЯ ТЕКСТ."
    folded = query.casefold()
    storage.db.create_function(
        "histoire_casefold", 1, lambda value: (value or "").casefold(), deterministic=True
    )
    window = storage.db.execute(
        "SELECT id FROM revisions WHERE id>? ORDER BY id LIMIT ?", (after, SEARCH_WINDOW_SIZE + 1)
    ).fetchall()
    boundary = window[min(len(window), SEARCH_WINDOW_SIZE) - 1][0] if window else after
    rows = _rows(
        storage,
        cutoff,
        "r.id>? AND r.id<=? AND (instr(histoire_casefold(r.text),?)>0 "
        "OR instr(histoire_casefold(r.caption),?)>0)",
        (after, boundary, folded, folded),
    )
    return _text_page(
        rows,
        "Результаты поиска; полные тексты доступны через /export.",
        "Далее: /search after {cursor} " + query,
        folded,
        boundary if len(window) > SEARCH_WINDOW_SIZE else None,
    )


def _history(storage: Storage, args: list[str], cutoff: int) -> str:
    if len(args) not in (1, 3) or (len(args) == 3 and args[1] != "after"):
        raise ValueError
    reference = _number(args[0])
    found = _rows(storage, cutoff, "r.id=?", (reference,), limit=1)
    if not found:
        return "Версия недоступна."
    row = found[0]
    key = (row["connection_id"], row["chat_id"], row["message_id"])
    where = "r.connection_id=? AND r.chat_id=? AND r.message_id=?"
    parameters: tuple[object, ...] = key
    if len(args) == 3:
        cursor = _number(args[2])
        previous = _rows(storage, cutoff, where + " AND r.id=?", (*key, cursor), limit=1)
        if not previous:
            return "Неверный курсор истории."
        source = previous[0]["source_at"]
        where += " AND (r.source_at>? OR (r.source_at=? AND r.id>?))"
        parameters = (*key, source, source, cursor)
    rows = _rows(storage, cutoff, where, parameters, order="r.source_at,r.id")
    return _text_page(
        rows,
        f"История сообщения по версии {reference}; показаны фрагменты.",
        f"Далее: /history {reference} after {{cursor}}",
    )


def _export(storage: Storage, args: list[str], cutoff: int) -> str | ArchiveDocument:
    if args and (len(args) != 2 or args[0] != "after"):
        raise ValueError
    after = _number(args[1], zero=True) if args else 0
    rows = _rows(storage, cutoff, "r.id>?", (after,), limit=EXPORT_PAGE_SIZE + 1)
    if not rows:
        return "Подходящих версий нет."
    lines: list[bytes] = []
    total = 0
    last = after
    for row in rows[:EXPORT_PAGE_SIZE]:
        media = storage.db.execute(
            "SELECT kind,state,expected_size,actual_size FROM media WHERE revision_id=? "
            "ORDER BY attachment_index",
            (row["id"],),
        ).fetchall()
        record = {
            name: row[name]
            for name in (
                "connection_id",
                "chat_id",
                "message_id",
                "source_at",
                "created_at",
                "first_seen_at",
                "deleted_at",
                "original_missing",
                "kind",
                "text",
                "caption",
            )
        }
        record.update(
            revision_id=row["id"],
            source_utc=_utc(row["source_at"]),
            chat_label=row["display_name"],
            media=[dict(item) for item in media],
        )
        line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )
        if total + len(line) > MAX_EXPORT_BYTES:
            if not lines:
                return "Одна версия превышает лимит экспорта 1 МиБ; данные не были усечены."
            break
        lines.append(line)
        total += len(line)
        last = row["id"]
    next_cursor = last if len(rows) > len(lines) else None
    caption = f"Экспорт: {len(lines)} версий, JSONL UTF-8. Файлы медиа не включены.\n" + (
        f"Далее: /export after {next_cursor}"
        if next_cursor is not None
        else "Конец текущего архива."
    )
    return ArchiveDocument(
        f"histoire-export-after-{after}.jsonl", b"".join(lines), caption, next_cursor
    )


def archive_command(
    storage: Storage, command: str, args: list[str], now: int
) -> str | ArchiveDocument:
    """Query current eligible content. Pages are live views, not a cross-command snapshot."""
    db = storage.db
    if db.execute("SELECT paused FROM capture_policy WHERE singleton=1").fetchone()[0]:
        return "Архив на паузе; просмотр и экспорт недоступны."
    if db.execute(
        "SELECT 1 FROM purge_operations WHERE connection_id IS NULL AND phase!='complete'"
    ).fetchone():
        return "Очистка архива не завершена; просмотр и экспорт недоступны."
    days = db.execute("SELECT retention_days FROM settings WHERE singleton=1").fetchone()[0]
    cutoff = 0 if days == 0 else now - days * 86400
    calls = 0
    exhausted = False

    def budget() -> int:
        nonlocal calls, exhausted
        calls += 1
        exhausted = calls > SQL_PROGRESS_CALLS
        return int(exhausted)

    db.set_progress_handler(budget, 1000)
    try:
        if command == "/search":
            return _search(storage, args, cutoff)
        if command == "/history":
            return _history(storage, args, cutoff)
        if command == "/export":
            return _export(storage, args, cutoff)
        return "Неизвестная команда архива."
    except ValueError:
        return "Формат: /search ТЕКСТ; /history ВЕРСИЯ [after ВЕРСИЯ]; /export [after ВЕРСИЯ]."
    except sqlite3.OperationalError:
        if not exhausted:
            raise
        return "Запрос слишком большой; уточните поиск или продолжите с курсором after."
    finally:
        db.set_progress_handler(None, 0)
