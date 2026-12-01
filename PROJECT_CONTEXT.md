# l’histoire: agent initialization and project context

Read this before starting work. Snapshot: 2026-11-13. Source is authoritative; recheck volatile facts and update this document after material architectural or task-state changes. This is project context, not permission to commit, deploy, send messages, access secrets, or modify production.

## Product and boundaries

l’histoire is a private, self-hosted Telegram Business archive. Each archive installation is bound to one configured owner and bot. It saves eligible newly observed private messages, captions, revisions, deletion records, and optionally supported attachments. The owner can search, export, configure retention and notifications, pause capture, and request purge. Owner-facing text is Russian; code and technical documentation are English.

It cannot recover content never captured, import old chat history, or guarantee capture across Telegram delivery gaps or downtime. Secret chats, groups, and channels are outside the capture scope. Do not invent a hosted service, public registration, web UI, AI processing, message-history import, or unrestricted multi-user access.

Experimental multi-account code exists: one bot routes explicitly configured owners to independent account runtimes and archives. Do not remove or merge its isolation boundaries under a single-owner assumption. Its existence in source does not establish production readiness.

## Verified source map

| Source | Responsibility |
| --- | --- |
| `pyproject.toml`, `uv.lock` | Python >=3.13,<3.14, aiogram 3.31.0, pinned dependencies and checks |
| `src/histoire/__main__.py`, `config.py` | CLI, startup configuration and status |
| `src/histoire/runtime.py` | Account lifecycle, workers, shared barriers, capture application; `run` and `run_accounts` |
| `src/histoire/multi.py` | `AccountRouter`: owner routing, persisted connection binding, per-account authorization |
| `src/histoire/telegram.py` | `normalize_update`, `PollEngine`, `AiogramTransport`: typed input, polling and sanitized Telegram operations |
| `src/histoire/events.py` | Small transport-independent event and attachment records; private fields excluded from repr |
| `src/histoire/access.py` | Verified business connections and private owner-only controls; expiring authorization cache |
| `src/histoire/storage.py`, `migrations/` | SQLite identity binding, transactions, schema upgrade, capture, revisions, media and notification intents |
| `src/histoire/media.py` | Bounded download queue, reservations, crash recovery and private file finalization |
| `src/histoire/notifications.py` | Durable owner notification queue, multipart progress, retries and saved media delivery |
| `src/histoire/filesystem.py`, `quota.py`, `maintenance.py` | Safe private paths, storage budget, retention, purge and cleanup |
| `src/histoire/commands.py`, `archive.py`, `settings_menu.py` | Owner controls, archive retrieval and settings |
| `src/histoire/events.py`, `telegram.py`, `storage.py`, `media.py` | View-once capture hooks, marked `TOS-GRAY`; see `docs/view-once-capture.md` |
| `src/histoire/backup.py` | Backup/restore validation and archive handling |
| `tests/`, `deploy/`, `compose.yaml`, `Dockerfile` | Synthetic regression tests and deployment tooling |

Confirm paths and symbols against source before editing. `docs/architecture.md` begins as a proposed 2026-11-04 design and contains historical decisions. It is not a current implementation inventory: for example, its original empty allowlist is superseded by automatic eligible-private-chat capture and activation/pause boundaries in storage.

## Data flow and invariants

Telegram long polling -> normalization -> verified owner/connection and capture policy -> transactional SQLite capture -> persisted notification/download jobs -> bounded workers -> private saved files / owner private bot chat.

The poller must not acknowledge an update before successful application. SQLite stores messages and revisions, deletion state, connection/chat policy, queue progress and cleanup intent. Media files use private generated paths; original filenames and Telegram file identifiers must not become trusted local paths. Notification retries have an at-least-once contract: ambiguous failures may duplicate delivery.

Capture is bounded by activation time, global and per-chat pauses, retention, and purge blocks. The bot's own private chat and the owner's edits are excluded. Deletion filtering for own messages uses the archived sender, not the deleting actor (not supplied by Telegram). Older rows may lack a sender.

Optional media and full-content delivery must obey account settings, verified authorization, retention and existing quotas. Event-only notifications must not leak saved media. Preserve source validation, size limits, retry handling, path checks, account isolation and recovery. Do not log raw updates, private message content, tokens, or identifiers.

## Storage and privacy

The running archive is plaintext SQLite plus optional local media, protected by private filesystem access. Encrypted offline backups do not encrypt the running database. Purge cannot retract previously delivered Telegram notifications/exports or erase old backups. Never inspect `.env`, credentials, correspondence, live databases or private server data to complete a synthetic coding task.

## Current work: deleted stickers (deployed and operations verified)

The request was to preserve and deliver deleted stickers through the existing archive flow. Static WEBP, animated TGS and video WEBM are covered.

Local implementation: `sticker` is a media kind in event records, Telegram normalization, storage validation, notification labels and `send_sticker` delivery. Upload filenames are derived from saved bytes (gzip magic becomes `.tgs`, EBML magic becomes `.webm`, otherwise `.webp`) because local media paths are opaque. Migration `007_stickers.sql` rebuilds the media table with the expanded kind constraint and copies the AUTOINCREMENT high-water mark through `sqlite_sequence`, including when no media rows remain, then updates the installation schema identity. `storage.py` targets schema 7 and supports 1 through 7. Schema 6, `notify_own_deletions`, `sender_id`, multi-account code, settings menus and other dirty files pre-date this task and were preserved rather than folded into sticker work.

Checked local results (2026-11-13): targeted `.venv/bin/pytest tests/test_telegram.py tests/test_notifications.py tests/test_storage.py tests/test_backup.py` -> 140 passed, 1 skipped, 2 subtests passed. Full `.venv/bin/pytest` -> 293 passed, 2 skipped, 2 subtests passed; skips are the `age` encryption round trip (operator tools absent) and the opt-in container test (`HISTOIRE_TEST_IMAGE` not set). `.venv/bin/ruff check src tests` passes and `.venv/bin/mypy` reports no issues in 21 source files. Tests cover three-format normalization, filename extension selection from saved bytes, deleted-sticker delivery through the mocked transport path, media-disabled and event-only sticker notifications, a populated schema-6-to-7 upgrade with sticker insertion, foreign-key and kind-constraint checks, empty-media sequence preservation, and rollback when migration 006 or 007 fails. `media.py` and `archive.py` are kind-agnostic and needed no sticker-specific changes.

Limits: tests use mocks and synthetic bytes; no live Telegram sticker send, real archived sticker or deployed restore was exercised. Production migration was subsequently verified as described below. Stickers deleted before capture remain unrecoverable. Telegram's per-format sticker size limits still apply at send time; no additional sticker-specific limit was added. Coordinator acceptance: reviewed task-specific changes and schema migration, independently reran the targeted suite (140 passed, 1 skipped, 2 subtests passed), Ruff and mypy successfully. The full-suite result above was reported by the Orca worker; it was not redundantly rerun by the coordinator.

Deployment follow-up (2026-11-13, explicitly authorized by the user): built release `stickers-d5c907fff823` natively on the existing server. Installed source hashes match the reviewed bundle; all three sticker formats pass offline checks inside the built image. Performed a successful encrypted scheduled backup, stopped writers under the operations lock, saved a private rollback snapshot, migrated all three account archives from schema 6 to 7 offline, and verified every non-installation table fingerprint, installation owner/bot binding, sequence state, quick_check and foreign keys before restart. Running image matches the release and reports healthy with zero restarts. Post-deploy scheduled backup succeeded: three encrypted account backups were created and uploaded; all accounts recovered healthy, host monitoring succeeded and the container restart count remained zero. Do not run local polling against this bot.

Repository review: GitHub main now carries the deployed implementation and is public. Deployment was previously a curated local bundle; it moves to a private companion repository with an SSH deploy workflow. Branch protection is configured separately on GitHub. Dependabot PR #2 proposes Python 3.15 despite the project's Python 3.13 constraint and has a failing container CI test; it was not merged or modified. The prepared release-candidate README header and final assets/brand PNGs already match the published design. Another ready unpublished design has not been identified; the user was asked for its location. No new design was invented or published.

Detailed tasks and acceptance criteria: `docs/sticker-support-plan.md`. The wider checkout still contains unrelated pre-existing modified and untracked work; a whole working-tree diff is not attributable to this task.

## Workspace safety and authority

The checkout contains substantial pre-existing modified and untracked work. Run `git status --short` before and after changes. A whole working-tree diff is not attributable to the current task. Preserve all user edits, especially configuration, deployment/security changes, multi-account work, own-deletion settings, migrations and branding. Do not reset, clean, stash, commit, or revert unrelated files. One writer owns this checkout at a time. No nested delegation.

The initial sticker implementation permitted local work only. The user subsequently explicitly authorized deployment to the existing server and updating the repository design. This does not authorize unrelated production changes, changing repository visibility, merging dependency PRs or live test messages. Commit/push/PR and other production writes require applicable explicit user authority. No new dependencies, global configuration changes, paid-credit purchases or provider fallback are authorized by this document.

## Verification and evidence contract

Use installed `.venv/bin/pytest`, `.venv/bin/ruff check .`, and `.venv/bin/mypy`; README also documents locked uv equivalents and a build. Run affected tests first; then the full suite and relevant static checks. Container tests are opt-in; backup encryption tests may require age tools. Record skips and baseline failures rather than treating them as passes.

Every worker must report changed paths, exact check commands/results, failing/skipped checks, and any remaining risk. Claims must point to source or test evidence. Do not claim live success from mocked tests, installed runtime state from source, or current server state from old docs. If source and docs disagree, identify the discrepancy and follow current verified code and user requirements.

The coordinating agent independently reviews the task-specific diff and migration safety, checks reported failures against source, and reruns a focused behavior/migration check when needed to validate the worker's result. A worker completion message alone is not acceptance. Do not edit concurrently with the worker. Maintain this context and the implementation plan so subsequent sessions can resume without reconstructing the task.

## Pre-publication check (2026-11-13)

See `docs/publication-security-check-2026-11-13.md`. The original review found no validated new exploit or token/key/archive disclosure; Gitleaks candidates were false positives.

Publication was completed on 2026-12-01. The two old non-noreply author commits were left intact; the personal email is public. AGPL-3.0 was chosen as the license, `main` carries the whole local implementation, the view-once branch was merged with the migration renumbered to 008 (schema 8), and secret scanning was added to CI. Deployment runs from the private companion repository `inevitabledawn/tg-histoire-deploy` on a self-hosted runner installed on the server; SSH ingress is IP-restricted, so the runner pulls instead of GitHub pushing. First live run: 2026-12-01, `main` at `3b92abf`, encrypted backup taken, three archives migrated to schema 8, container healthy with zero restarts. Raw security evidence stays private/ignored under `config.local.final-security/`; OS-image advisories were not refreshed.
