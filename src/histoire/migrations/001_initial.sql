-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
CREATE TABLE installation (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 1)
);
CREATE TABLE settings (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    retention_days INTEGER NOT NULL CHECK(retention_days BETWEEN 1 AND 3650),
    notification_mode TEXT NOT NULL CHECK(notification_mode IN ('off','event_only','full_text')),
    media_enabled INTEGER NOT NULL CHECK(media_enabled IN (0,1)),
    notification_chat_id INTEGER,
    missed_notifications INTEGER NOT NULL DEFAULT 0 CHECK(missed_notifications >= 0)
);
CREATE TABLE connections (
    connection_id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    checked_at INTEGER NOT NULL
);
CREATE TABLE chats (
    connection_id TEXT NOT NULL REFERENCES connections(connection_id),
    chat_id INTEGER NOT NULL,
    selected INTEGER NOT NULL DEFAULT 0 CHECK(selected IN (0,1)),
    paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)),
    observed_at INTEGER NOT NULL,
    capture_start INTEGER,
    generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
    PRIMARY KEY(connection_id,chat_id)
);
CREATE TABLE messages (
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at INTEGER,
    first_seen_at INTEGER NOT NULL,
    deleted_at INTEGER,
    original_missing INTEGER NOT NULL CHECK(original_missing IN (0,1)),
    current_revision_id INTEGER,
    current_source_at INTEGER,
    current_order INTEGER,
    PRIMARY KEY(connection_id,chat_id,message_id),
    FOREIGN KEY(connection_id,chat_id) REFERENCES chats(connection_id,chat_id)
);
CREATE INDEX messages_retention ON messages(COALESCE(created_at,first_seen_at));
CREATE TABLE revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    update_id INTEGER NOT NULL,
    source_at INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('new','edit')),
    text TEXT,
    caption TEXT,
    media_group_id TEXT,
    UNIQUE(connection_id,chat_id,message_id,update_id),
    FOREIGN KEY(connection_id,chat_id,message_id) REFERENCES messages ON DELETE CASCADE
);
CREATE TABLE receipts (
    bot_id INTEGER NOT NULL,
    update_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    identity TEXT NOT NULL,
    processed_at INTEGER NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('applied','ignored')),
    reason TEXT,
    PRIMARY KEY(bot_id,update_id)
);
CREATE INDEX receipts_age ON receipts(processed_at);
CREATE TABLE notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    revision_id INTEGER REFERENCES revisions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('new','edit','delete')),
    update_id INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    mode_ceiling TEXT NOT NULL CHECK(mode_ceiling IN ('event_only','full_text')),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','cancelled','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    error_code TEXT,
    UNIQUE(connection_id,chat_id,message_id,update_id,kind),
    FOREIGN KEY(connection_id,chat_id,message_id) REFERENCES messages ON DELETE CASCADE
);
CREATE INDEX notifications_pending ON notifications(state,next_attempt_at);
CREATE TABLE media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    revision_id INTEGER NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    attachment_index INTEGER NOT NULL,
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('photo','video','voice','document')),
    file_id TEXT NOT NULL,
    file_unique_id TEXT,
    original_name TEXT,
    mime_type TEXT,
    expected_size INTEGER CHECK(expected_size IS NULL OR expected_size >= 0),
    actual_size INTEGER CHECK(actual_size IS NULL OR actual_size >= 0),
    relative_path TEXT UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('disabled','pending','downloading','ready','oversize','queue_full','unavailable','skipped','failed','cancelled')),
    reservation_bytes INTEGER NOT NULL DEFAULT 0 CHECK(reservation_bytes >= 0),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    error_code TEXT,
    UNIQUE(revision_id,attachment_index),
    FOREIGN KEY(connection_id,chat_id,message_id) REFERENCES messages ON DELETE CASCADE
);
CREATE INDEX media_pending ON media(state,next_attempt_at);
CREATE TABLE purge_requests (
    nonce_digest TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    control_chat_id INTEGER NOT NULL,
    connection_id TEXT,
    chat_id INTEGER,
    expires_at INTEGER NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0 CHECK(consumed IN (0,1)),
    CHECK((connection_id IS NULL AND chat_id IS NULL) OR (connection_id IS NOT NULL AND chat_id IS NOT NULL))
);
CREATE TABLE purge_operations (
    id TEXT PRIMARY KEY,
    connection_id TEXT,
    chat_id INTEGER,
    generation INTEGER,
    phase TEXT NOT NULL CHECK(phase IN ('draining','deleting','cleaning','complete')),
    created_at INTEGER NOT NULL,
    CHECK((connection_id IS NULL AND chat_id IS NULL) OR (connection_id IS NOT NULL AND chat_id IS NOT NULL))
);
CREATE TABLE file_cleanup (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    connection_id TEXT,
    chat_id INTEGER,
    operation_id TEXT REFERENCES purge_operations(id),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','done','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    error_code TEXT
);
CREATE INDEX cleanup_pending ON file_cleanup(state,next_attempt_at);
