# Deleted sticker support: implementation plan

## Required initialization

Read root `AGENTS.md` and `PROJECT_CONTEXT.md` first. Verify source and current Git status. The coordinator will review your task-specific diff and independently verify behavior and migration evidence before acceptance. Update the root context with final checked results and unresolved limits.

## Outcome

Capture stickers from Telegram Business messages and deliver their saved original bytes to the verified owner after deletion. Cover static WEBP, animated TGS, and video WEBM stickers. Existing capture selection, media settings, notification modes, retention, limits, retry behavior, and authorization remain in force. Stickers deleted before capture cannot be recovered by this change.

## Ownership and authority

One Orca worker, agent `opencode`, model `opencode/deepseek-v4.1-flash-free`, owns the sequential tasks below in this checkout. The coordinator stops editing application code while the worker runs. Preserve all pre-existing dirty and untracked work; do not reset, stash, or overwrite it. No nested delegation. No commit, push, deployment, publication, production writes, live bot messages, secret access, or global configuration changes.

## Starting state

Partial implementation exists in events.py, telegram.py, storage.py, notifications.py, migrations/007_stickers.sql, README.md, and related tests. It adds a sticker kind, schema 7 migration, sticker normalization and upload, and a deleted-sticker notification test. Review this implementation rather than recreating it. Several touched files already contained unrelated user changes before sticker work.

The latest targeted run was:

`.venv/bin/pytest tests/test_telegram.py tests/test_notifications.py tests/test_storage.py tests/test_backup.py`

Result: 129 passed, 1 skipped, 3 failed. The failures are obsolete schema expectations: test_foreign_keys_and_newer_schema_rejected uses version 7 as unknown; test_failed_current_upgrade_rolls_back_entire_migration expects recovered version 6; test_backup_restore_rejects_unknown_schema parametrizes version 7 as unknown. Update these for current schema 7 (unknown version 8), and inject migration failure into migration 007 to cover its rollback.

## Task 1: Storage compatibility and migration

Inspect all affected callers, schema checks, backup/restore checks, and existing migration tests. Verify migration 007 preserves every media row, foreign keys, indexes, states, counters, paths, and AUTOINCREMENT high-water mark. Add a focused populated schema-6-to-7 regression test, including sticker insertion after upgrade and existing media preservation. Cover rollback on migration-007 failure. Update stale current-version expectations only where required; retain historic fixtures and migrations unchanged. Check deploy helpers for hardcoded schema assumptions without changing unrelated behavior.

## Task 2: Complete capture and delivery

Review sticker normalization for the three Telegram formats and their file metadata. Ensure archive validation accepts stickers and deletion notifications label and send them correctly. Saved files have opaque local names; verify upload filename selection for WEBP, gzip TGS, and EBML WEBM with focused tests. Reuse existing download, private path handling, size limits, notification delivery and retry code. Keep all authorization checks. Include media-disabled or event-only coverage where existing generic tests do not establish behavior for stickers. No new dependencies or speculative features.

## Task 3: Verification and handoff

Run the targeted tests above, then `.venv/bin/pytest`, `.venv/bin/ruff check src tests`, and `.venv/bin/mypy` as appropriate to repository configuration. Format only newly added or modified sticker code if necessary. Resolve failures introduced by sticker work. Identify unrelated baseline failures precisely without sweeping cleanup. Review final diff and Git status. Update README only for user-visible sticker behavior and any migration limitation that actually matters.

## Acceptance evidence

- All three sticker formats normalize into an archived media attachment.
- A captured and saved deleted sticker is sent to the owner through send_sticker with original bytes and the matching filename extension.
- Migration 6 to 7 preserves populated archive data and sequence state; failure rolls back.
- Existing media and notification safety behavior remains intact.
- Report exact commands, results, skipped checks and limitations, changed paths, and any blockers. Local mocks do not constitute live Telegram proof.

## Scope paths

`src/histoire/events.py`, `src/histoire/telegram.py`, `src/histoire/storage.py`, `src/histoire/notifications.py`, `src/histoire/migrations/007_stickers.sql`, `tests/test_telegram.py`, `tests/test_notifications.py`, `tests/test_storage.py`, `tests/test_backup.py`, `tests/test_media.py` if needed, `README.md`, and this plan. Expand only for a concrete sticker/schema caller identified in source and explain why.

## Prior dispatch status

The Orca worker-start attempt was rejected before a worker was started: `agent_unconfigured: Agent launcher opencode2 is disabled or unavailable`. Request ID: `e3330537-5b55-4575-a9a3-f87ad52d9b74`. The local opencode2 CLI and requested free model were discovered successfully, but Orca launcher availability is a separate prerequisite. No fallback agent or model was launched. Enable the opencode2 launcher in Orca before dispatching this plan. Implementation remains partial with the three recorded targeted test failures.

## Updated dispatch request

The user corrected the launcher to ordinary `opencode`; use the available `opencode/deepseek-v4.1-flash-free` model. The prior opencode2 rejection does not establish the availability of this launcher.

## Local completion evidence (2026-11-13)

Implementation complete in this checkout; accepted by the coordinator after source/diff review and independent targeted verification.

- Migration `007_stickers.sql` now copies the media AUTOINCREMENT high-water mark from `sqlite_sequence` before dropping the old table, so an archive whose media rows were all deleted still avoids identifier reuse.
- `.venv/bin/pytest tests/test_telegram.py tests/test_notifications.py tests/test_storage.py tests/test_backup.py`: 140 passed, 1 skipped, 2 subtests passed.
- `.venv/bin/pytest`: 293 passed, 2 skipped, 2 subtests passed. Skips: operator `age` tools absent; opt-in container test without `HISTOIRE_TEST_IMAGE`.
- `.venv/bin/ruff check src tests`: all checks passed. `.venv/bin/mypy`: no issues in 21 source files.
- Added coverage: populated schema-6-to-7 upgrade preserving every media column and the sequence, sticker insertion with a new identifier, kind/FK enforcement, empty-media sequence preservation, rollback for failures injected into migration 006 and migration 007, three sticker formats (static WEBP, animated TGS, video WEBM) normalization and upload-extension selection, deleted-sticker delivery, media-disabled sticker text without file delivery, and event-only sticker redaction. Backup restore validation now covers schemas 6 and 7 and rejects unknown version 8.
- `tests/test_media.py` was not changed: the download worker is kind-agnostic and already stores original sticker bytes under opaque private names.
- Remaining limits: all proof is local, mocked or synthetic. No live Telegram sticker send, real archived sticker, deployed schema upgrade, backup restore of a real archive, or coordinator review was performed. No deployment or commit was authorized.


## Coordinator acceptance (2026-11-13)

Reviewed normalization, upload dispatch, storage validation, migration 007, data/sequence preservation tests, notification privacy tests and backup compatibility. Independently reran the targeted suite: 140 passed, 1 skipped, 2 subtests passed. Independently reran Ruff (src/tests) and mypy: both passed. Full suite evidence remains the worker report (293 passed, 2 skipped, 2 subtests passed). No source changes were needed after review. Root context updated. Live Telegram and production migration remain unverified; no commit or deployment performed.
