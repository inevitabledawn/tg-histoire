-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
ALTER TABLE messages ADD COLUMN sender_id INTEGER;
ALTER TABLE settings ADD COLUMN notify_own_deletions INTEGER NOT NULL DEFAULT 1 CHECK(notify_own_deletions IN (0,1));

CREATE TABLE installation_v6 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 6)
);
INSERT INTO installation_v6 SELECT singleton,owner_id,bot_id,6 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v6 RENAME TO installation;
