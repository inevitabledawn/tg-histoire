-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
CREATE TABLE notifications_v9 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    revision_id INTEGER REFERENCES revisions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('new','edit','delete','view_once')),
    update_id INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    mode_ceiling TEXT NOT NULL CHECK(mode_ceiling IN ('event_only','full_text')),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','cancelled','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    error_code TEXT,
    next_part INTEGER NOT NULL DEFAULT 0 CHECK(next_part >= 0),
    UNIQUE(connection_id,chat_id,message_id,update_id,kind),
    FOREIGN KEY(connection_id,chat_id,message_id) REFERENCES messages ON DELETE CASCADE
);
INSERT INTO notifications_v9 SELECT * FROM notifications;
DROP TABLE notifications;
ALTER TABLE notifications_v9 RENAME TO notifications;
CREATE INDEX notifications_pending ON notifications(state,next_attempt_at);

CREATE TABLE installation_v9 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 9)
);
INSERT INTO installation_v9 SELECT singleton,owner_id,bot_id,9 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v9 RENAME TO installation;
