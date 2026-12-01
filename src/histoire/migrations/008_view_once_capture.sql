-- Copyright (C) 2026 inevitabledawn
-- SPDX-License-Identifier: AGPL-3.0-only
ALTER TABLE media ADD COLUMN urgent INTEGER NOT NULL DEFAULT 0 CHECK(urgent IN (0,1));
-- View-once capture priority; see docs/view-once-capture.md.

CREATE TABLE installation_v8 (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    owner_id INTEGER NOT NULL CHECK(owner_id > 0),
    bot_id INTEGER NOT NULL CHECK(bot_id > 0),
    schema_version INTEGER NOT NULL CHECK(schema_version = 8)
);
INSERT INTO installation_v8 SELECT singleton,owner_id,bot_id,8 FROM installation;
DROP TABLE installation;
ALTER TABLE installation_v8 RENAME TO installation;
