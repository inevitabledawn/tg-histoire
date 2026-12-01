# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Durable cleanup. Call database functions exclusively on the storage owner thread."""

import hashlib
import secrets
import sqlite3
import time
from pathlib import Path

from histoire.filesystem import safe_media_path


def request_purge(
    db: sqlite3.Connection,
    owner_id: int,
    now: int,
    connection_id: str | None = None,
    chat_id: int | None = None,
) -> str:
    if (connection_id is None) != (chat_id is None):
        raise ValueError("invalid_scope")
    if (
        connection_id is not None
        and not db.execute(
            "SELECT 1 FROM chats WHERE connection_id=? AND chat_id=? AND selected=1",
            (connection_id, chat_id),
        ).fetchone()
    ):
        raise ValueError("unknown_scope")
    nonce = secrets.token_urlsafe(24)
    db.execute("DELETE FROM purge_requests WHERE expires_at <= ? OR consumed=1", (now,))
    db.execute(
        "INSERT INTO purge_requests VALUES(?,?,?,?,?,?,0)",
        (
            hashlib.sha256(nonce.encode()).hexdigest(),
            owner_id,
            owner_id,
            connection_id,
            chat_id,
            now + 300,
        ),
    )
    return nonce


def confirm_purge(db: sqlite3.Connection, nonce: str, owner_id: int, now: int) -> str | None:
    row = db.execute(
        "SELECT * FROM purge_requests WHERE nonce_digest=? AND owner_id=? "
        "AND control_chat_id=? AND consumed=0 AND expires_at>?",
        (hashlib.sha256(nonce.encode()).hexdigest(), owner_id, owner_id, now),
    ).fetchone()
    if row is None:
        return None
    db.execute("UPDATE purge_requests SET consumed=1 WHERE nonce_digest=?", (row["nonce_digest"],))
    scope = (row["connection_id"], row["chat_id"])
    where = "" if scope[0] is None else " WHERE connection_id=? AND chat_id=?"
    args = () if scope[0] is None else scope
    if scope[0] is None:
        db.execute("UPDATE capture_policy SET paused=1 WHERE singleton=1")
    db.execute("UPDATE chats SET paused=1,generation=generation+1" + where, args)
    db.execute("UPDATE notifications SET state='cancelled'" + where, args)
    operation = secrets.token_hex(16)
    db.execute(
        "INSERT INTO purge_operations(id,connection_id,chat_id,generation,phase,created_at) "
        "VALUES(?,?,?,0,'draining',?)",
        (operation, *scope, now),
    )
    return operation


def _enqueue_files(
    db: sqlite3.Connection, connection: str, chat: int, message: int, operation: str | None = None
) -> None:
    db.execute(
        "INSERT OR IGNORE INTO file_cleanup(path,connection_id,chat_id,operation_id,state,"
        "attempts,next_attempt_at) SELECT relative_path,connection_id,chat_id,?,'pending',0,0 "
        "FROM media WHERE connection_id=? AND chat_id=? AND message_id=? "
        "AND relative_path IS NOT NULL",
        (operation, connection, chat, message),
    )


def retention_batch(db: sqlite3.Connection, now: int, limit: int = 100) -> int:
    db.execute("DELETE FROM file_cleanup WHERE state='done'")
    db.execute(
        "DELETE FROM purge_operations WHERE phase='complete' AND created_at<? "
        "AND NOT EXISTS(SELECT 1 FROM file_cleanup WHERE operation_id=purge_operations.id)",
        (now - 86400,),
    )
    days = db.execute("SELECT retention_days FROM settings").fetchone()[0]
    if days:
        # Keep a durable floor so relaxing retention cannot recreate deleted content.
        cutoff = now - days * 86400
        db.execute(
            "UPDATE capture_policy SET capture_since=MAX(capture_since,?) WHERE singleton=1",
            (cutoff,),
        )
        db.execute(
            "UPDATE chats SET capture_start=MAX(COALESCE(capture_start,0),?)",
            (cutoff,),
        )
    rows = db.execute(
        "SELECT connection_id,chat_id,message_id FROM messages "
        "WHERE ? > 0 AND COALESCE(created_at,first_seen_at) < ? LIMIT ?",
        (days, now - days * 86400, limit),
    ).fetchall()
    for row in rows:
        _enqueue_files(db, *row)
        db.execute(
            "DELETE FROM messages WHERE connection_id=? AND chat_id=? AND message_id=?", tuple(row)
        )
    db.execute("DELETE FROM receipts WHERE processed_at < ?", (now - 8 * 86400,))
    db.execute(
        "DELETE FROM chats WHERE selected=0 AND paused=0 AND observed_at < ? "
        "AND NOT EXISTS(SELECT 1 FROM messages m WHERE m.connection_id=chats.connection_id "
        "AND m.chat_id=chats.chat_id)",
        (now - 86400,),
    )
    return len(rows)


def purge_batch(db: sqlite3.Connection, limit: int = 100) -> bool:
    op = db.execute(
        "SELECT * FROM purge_operations WHERE phase!='complete' ORDER BY created_at LIMIT 1"
    ).fetchone()
    if op is None:
        return False
    # The runtime holds its shared external-action barrier while advancing purge.
    db.execute(
        "UPDATE purge_operations SET phase='deleting' WHERE id=? AND phase='draining'", (op["id"],)
    )
    args = () if op["connection_id"] is None else (op["connection_id"], op["chat_id"])
    where = "" if not args else " WHERE connection_id=? AND chat_id=?"
    rows = db.execute(
        "SELECT connection_id,chat_id,message_id FROM messages" + where + " LIMIT ?", (*args, limit)
    ).fetchall()
    for row in rows:
        _enqueue_files(db, row[0], row[1], row[2], op["id"])
        db.execute(
            "DELETE FROM messages WHERE connection_id=? AND chat_id=? AND message_id=?", tuple(row)
        )
    if not rows:
        db.execute("DELETE FROM purge_requests" + where, args)
        db.execute(
            "DELETE FROM chats WHERE selected=0 AND paused=0"
            + ("" if not args else " AND connection_id=? AND chat_id=?"),
            args,
        )
        pending = db.execute(
            "SELECT 1 FROM file_cleanup WHERE state!='done'"
            + ("" if not args else " AND connection_id=? AND chat_id=?"),
            args,
        ).fetchone()
        db.execute(
            "UPDATE purge_operations SET phase=? WHERE id=?",
            ("cleaning" if pending else "complete", op["id"]),
        )
    return True


def cleanup_files(db: sqlite3.Connection, directory: Path, now: int | None = None) -> int:
    now = int(time.time()) if now is None else now
    rows = db.execute(
        "SELECT * FROM file_cleanup WHERE state!='done' AND next_attempt_at<=? LIMIT 100", (now,)
    ).fetchall()
    done = 0
    for row in rows:
        try:
            safe_media_path(directory, row["path"]).unlink(missing_ok=True)
        except (OSError, RuntimeError):
            db.execute(
                "UPDATE file_cleanup SET attempts=attempts+1,next_attempt_at=?,"
                "error_code='unlink_failed' WHERE id=?",
                (now + 60, row["id"]),
            )
        else:
            db.execute(
                "UPDATE file_cleanup SET state='done',error_code=NULL WHERE id=?", (row["id"],)
            )
            done += 1
    return done
