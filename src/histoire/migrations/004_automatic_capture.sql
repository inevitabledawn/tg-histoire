-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
CREATE TABLE capture_policy (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    capture_since INTEGER NOT NULL CHECK(capture_since >= 0),
    paused INTEGER NOT NULL CHECK(paused IN (0,1))
);
CREATE TABLE installation_v4 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 4)
);
INSERT INTO installation_v4 SELECT singleton,owner_id,bot_id,4 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v4 RENAME TO installation;
