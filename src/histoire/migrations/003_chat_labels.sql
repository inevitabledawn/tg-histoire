-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
ALTER TABLE chats ADD COLUMN display_name TEXT;
CREATE TABLE installation_v3 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 3)
);
INSERT INTO installation_v3 SELECT singleton,owner_id,bot_id,3 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v3 RENAME TO installation;
