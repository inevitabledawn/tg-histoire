-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
CREATE TABLE media_v7 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    revision_id INTEGER NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    attachment_index INTEGER NOT NULL,
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('photo','video','video_note','voice','document','sticker')),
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
INSERT INTO media_v7 SELECT * FROM media;
-- Copy the source high-water mark even when every media row was already deleted.
DELETE FROM sqlite_sequence WHERE name='media_v7';
INSERT INTO sqlite_sequence(name,seq) SELECT 'media_v7',seq FROM sqlite_sequence WHERE name='media';
DROP TABLE media;
ALTER TABLE media_v7 RENAME TO media;
CREATE INDEX media_pending ON media(state,next_attempt_at);

CREATE TABLE installation_v7 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 7)
);
INSERT INTO installation_v7 SELECT singleton,owner_id,bot_id,7 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v7 RENAME TO installation;
