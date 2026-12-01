-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
CREATE TABLE settings_v5 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    retention_days INTEGER NOT NULL CHECK(retention_days BETWEEN 0 AND 3650),
    notification_mode TEXT NOT NULL CHECK(notification_mode IN ('off','event_only','full_text')),
    media_enabled INTEGER NOT NULL CHECK(media_enabled IN (0,1)),
    notification_chat_id INTEGER,
    missed_notifications INTEGER NOT NULL DEFAULT 0 CHECK(missed_notifications >= 0)
);
INSERT INTO settings_v5 SELECT * FROM settings;
DROP TABLE settings;
ALTER TABLE settings_v5 RENAME TO settings;

CREATE TABLE installation_v5 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 5)
);
INSERT INTO installation_v5 SELECT singleton,owner_id,bot_id,5 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v5 RENAME TO installation;
