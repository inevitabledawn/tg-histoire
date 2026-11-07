# Histoire architecture

Status: proposed implementation design, not running software or an audited system.
Date: 2026-11-04. Source of requirements: [project concept](../telegram-private-archive-concept.md).

## Implemented capture-policy amendment (2026-11-04)

The owner subsequently requested automatic capture of all private chats permitted by
Telegram on verified owner connections. This supersedes manual allowlist selection below.
Schema 4 persists an activation boundary and global pause; existing explicit chat pauses
survive restart and retention. The bot's own chat is always excluded. Global purge and
restore block known and unknown chats until explicit `/chats resume all`. Capture never
fetches history or reconstructs content created before its applicable boundary.

## 1. Intent and decisions

Build a self-hosted archive for one explicitly configured Telegram owner. Preserve received text, captions, edits, and deletion evidence from selected private business chats. Keep processing and storage on the owner's host. The first delivery is a text prototype; the complete first release includes optional ordinary media, quotas, retention, and recovery.

Decisions below are engineering recommendations derived from the concept, not additional user-approved product requirements.

| Approach | Tradeoff | Decision |
| --- | --- | --- |
| One Python process, SQLite, long polling | Simple deployment and transactional local state; bounded throughput and one active instance | Selected for one owner |
| Webhook service and a durable queue | Useful for externally hosted ingestion; needs inbound networking and more operational components | Deferred until polling is demonstrably insufficient |
| Separate workers with PostgreSQL | Supports multiple processes and higher concurrency; adds database administration | Outside the single-owner scope |

Use aiogram for typed Telegram objects and API calls, standard-library `sqlite3` for storage, and Docker Compose for eventual deployment. No ORM, broker, Redis, web panel, public registration, user-account client, AI processing, or plugin framework. Pin supported Python, aiogram, dependencies, and container images when runnable packaging is implemented; this design does not prescribe untested versions.

## 2. Boundaries and data flow

```mermaid
flowchart TD
    Telegram[Telegram Bot API] -->|long polling| Poller[Sequential ingestion]
    Poller --> Gate[Owner, connection and chat policy]
    Gate --> Archive[Archive and command services]
    Archive -->|one transaction per update| DB[(SQLite)]
    DB --> Notifications[Notification worker]
    Notifications -->|bot identity, owner private chat| Telegram
    DB --> Media[Bounded media worker]
    Media -->|Telegram files only| Telegram
    Media --> Files[Private local media directory]
    Cleanup[Retention and purge] --> DB
    Cleanup --> Files
```

All components run in one process on one host. SQLite and files stay on a local filesystem. Only Telegram API/file requests leave the application. Operator-managed encrypted backups are a separate trust boundary. No application HTTP listener or developer-operated service is needed.

Proposed files are responsibilities, not a requirement to create empty scaffolding:

| Future path | Responsibility |
| --- | --- |
| `src/histoire/__main__.py` | Lifecycle, singleton lock, startup validation, shutdown |
| `src/histoire/config.py` | Typed startup settings and validation, no secret representations |
| `src/histoire/telegram.py` | Polling, API adapter, normalization, bounded retry policy |
| `src/histoire/access.py` | Owner, private control chat, connection and chat authorization |
| `src/histoire/archive.py` | New/edit/delete state transitions and notification intents |
| `src/histoire/commands.py` | Owner commands, settings and one-use purge confirmation |
| `src/histoire/storage.py` | SQL, transactions, migrations and queries scoped by connection/chat |
| `src/histoire/notifications.py` | Durable notification delivery and retry |
| `src/histoire/media.py` | Stage 2 downloads, reservations, finalization and recovery |
| `src/histoire/maintenance.py` | Retention, purge, file cleanup and storage accounting |
| `src/histoire/migrations/` | Ordered SQL migrations bundled with the package |
| `tests/` | Synthetic events, access tests, crash/failure injection and deployment checks |

Use plain functions and small data records. Normalized events contain only fields needed by the archive. Do not persist raw updates, nested replied-to messages, contacts, locations, or arbitrary API responses. Storage functions take explicit connection/chat keys; transport objects never become SQL fragments or filesystem paths.

## 3. Access and configuration

Required startup inputs: token file, positive numeric owner ID, data directory. Bind the database to the owner ID and bot ID from `getMe`; reject an existing database belonging to another identity. Token replacement for the same bot is allowed. Switching bots or owners requires a deliberate new installation.

Recommended initial defaults:

| Setting | Default and rule |
| --- | --- |
| Chat selection | Empty allowlist; archive nothing until explicitly selected |
| Notifications | Event-only; choices are `off`, `event_only`, `full_text` |
| Media | Disabled; enable only after Stage 2 |
| Retention | 30 days from message creation; edits do not extend it |
| Total archive budget | 1 GiB, counting DB, journals, media and temporary files |
| Free-space reserve | 256 MiB; pause ingestion below this reserve |
| Per-file cap | 10 MiB and never above the verified hosted API limit |
| Media concurrency | One download; at most 100 queued/reserved jobs |
| Disconnect | Stop new capture and pending sends/downloads; retain existing archive under normal retention |

Startup configuration owns secrets, identity, paths, and hard resource ceilings. Persist owner-editable choices (allowlist, retention, notification mode, media enablement) in SQLite. `/settings` cannot change identity or relax hard limits. Validate all values and unknown configuration keys before polling. Secrets are mounted read-only; do not pass them in command-line arguments.

Every command and callback requires both `from_user.id == owner_id` and the owner's direct private chat. Ignore business messages as commands even when they contain `/purge`. Reject inline callbacks, missing sender/chat information, group contexts, and stale or forged callback payloads. `/start` establishes the notification chat only after this same check; failed notification delivery never changes the destination.

For business events, validate the connection's owner and enabled state independently of the message sender: a correspondent is not the owner. Resolve unknown connections with `getBusinessConnection` before storing content. Network uncertainty pauses that update; confirmed foreign/disabled connections are discarded without content. Refresh known connections at startup and after a configurable bounded cache interval (proposed 60 seconds); connection updates invalidate the cache immediately. This leaves a documented revocation-observation window and cannot detect a remote change before Telegram exposes it.

Only private chats in the local allowlist may produce archive content. Telegram-side recipient selection is an additional outer filter. `/chats` can show minimal IDs for private chats observed on an authorized connection, without saving their messages before selection; expire unselected discovery records after 24 hours. The Bot API is not treated as a way to enumerate all owner conversations. New connection IDs require fresh allowlist selection; never silently merge them with old connections.

## 4. Ingestion and commit contract

The application owns a small sequential `getUpdates` loop using aiogram's API client. Do not rely on a dispatcher task finishing eventually. aiogram documents `handle_as_tasks=True` as scheduling work without awaiting its result; that behavior alone does not provide the archive's commit guarantee. [aiogram dispatcher documentation](https://docs.aiogram.dev/en/latest/dispatcher/dispatcher.html)

Request only `business_connection`, `business_message`, `edited_business_message`, `deleted_business_messages`, `message`, and `callback_query`. Still handle unexpected types explicitly because selection changes may leave queued updates.

For each update, in delivery order:

1. Validate envelope and authorization; perform any necessary connection lookup outside the DB transaction.
2. Begin one short transaction. Check the receipt for this bot/update ID.
3. If new and accepted, apply archive or command changes and create notification/media intents. If deliberately ignored, record only a content-free reason code. Insert the receipt in the same transaction.
4. Commit. Only then advance the in-memory polling offset past that update. Never advance past an uncommitted update in a returned batch.
5. Notifications and downloads run from durable jobs after commit, outside ingestion transactions.

At every process start, first poll without an offset, replaying any still-unconfirmed updates through receipts. Do not initialize from the historical maximum update ID. After an idle week, reset the in-memory offset to omitted before polling again. Receipts are kept for eight days and removed by local age, not numeric ID. Unexpected repeated IDs within that window with conflicting normalized event identity must halt ingestion instead of silently discarding data.

Telegram confirms updates when a later offset is requested; updates expire after at most 24 hours, and IDs may restart randomly after a week without updates. Hosted `getFile` downloads are limited to 20 MB at the time of this review. These are external limits, not completeness guarantees. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates), [Update](https://core.telegram.org/bots/api#update), [getFile](https://core.telegram.org/bots/api#getfile)

Use a small bounded batch (proposed 20). On storage failure, roll back and stop offset advancement. Keep the current failed update in memory and retry with bounded backoff; process restart permits Telegram redelivery. Unknown irrelevant types may be ignored with a reason code. Malformed supported events and programming errors stop ingestion with a sanitized failure code, rather than acknowledging lost content. There is no automatic dead-letter archive containing raw messages.

Startup rejects an active webhook with an actionable error; it does not drop queued events or silently replace delivery configuration. One process lock covers the data directory. A Telegram polling conflict is fatal and indicates another instance. Shutdown stops new polls, finishes or rolls back the current transaction, cancels network tasks, and closes SQLite.

## 5. Persistent model

All timestamps use UTC. Telegram IDs use signed 64-bit integer columns; connection IDs remain strings. The common message key `K` is `(connection_id, chat_id, message_id)`; never query an archive by message ID alone.

| Table | Key and important fields | Invariant |
| --- | --- | --- |
| `installation` | Singleton: owner ID, bot ID, schema version | Identity cannot silently change |
| `settings` | Singleton: retention, notifications, media preference | Validated values only |
| `connections` | Connection ID, owner ID, enabled, checked time | Only verified owner connections persisted |
| `chats` | Connection/chat key, selected, observed time, capture start, generation | Selection and generation govern future work |
| `messages` | K, created time, first seen, deletion observed time, original missing, current revision | Deletion is monotonic; never resurrect a deleted message |
| `revisions` | K + source update ID, source date/edit date, kind, text, caption, supported media metadata | Immutable observed versions; cascading message ownership |
| `receipts` | Bot/update ID, event type, processed time, outcome, non-content event identity | Commit marker; no raw text, payload hash, token or file reference |
| `notifications` | Job ID, unique event/message/kind, revision reference, scope generation, mode ceiling, state, attempts, next attempt | No copied message body; durable intent created with archive change |
| `media` | Revision/attachment key, file ID, generated relative path, expected/actual size, state, reservation | Every file belongs to exactly one archived revision |
| `purge_requests` | Random nonce digest, owner/control chat, exact scope, expiry, consumed state | One use, expires after five minutes, consumed atomically |
| `purge_operations` | Operation ID, scope, generation, phase (`draining`, `deleting`, `cleaning`, `complete`) | Durable recovery barrier; incomplete operations prevent capture and sends for their scope |
| `file_cleanup` | Generated path, scope, state, retry time | Survives cascading archive removal until unlink succeeds |

Enforce foreign keys, uniqueness and valid states in SQL. Index retention time, scoped message lookup and pending job time. New message replay has no effect; distinct edit updates remain distinct observed versions even if text is identical. The current revision is selected by source event time, with receipt order as tie-breaker; source update IDs are not a permanent clock.

An edit arriving before its original creates a partial message (`original_missing=true`). A later original fills history without displacing a newer edit. Deletion events have an observation time, not an invented exact deletion time. Later message/edit observations may fill retained history but never clear deletion. Content admission checks creation time against retention and the chat's capture start, so messages created before initial selection or before a purge/resume boundary are not reconstructed from later edits; describe this intentional boundary in `/chats`.

An unknown deletion has no original timestamp. For an active selected scope, store a metadata-only tombstone with receipt-time retention and send no notification. This is an explicit exception for newly observed deletion metadata: the message may predate selection, purge, or retention, and the application cannot classify its age. It contains only the scoped ID and observation time, never recovered content. Duplicate update receipts prevent replay of already processed deletions across purge; a distinct later event may create a fresh silent tombstone. A later original must still pass content admission and cannot clear the tombstone. Paused/unselected scopes store no tombstones. Test this separately from the guarantee that expired or purged message content is not reconstructed.

Use WAL, `synchronous=FULL`, foreign keys on every connection, and a finite busy timeout. A single dedicated DB thread owns the connection; asynchronous services submit complete, short transactions to it. No awaits or network calls inside a transaction. This prevents concurrent coroutine transactions interleaving on one connection. WAL requires a local filesystem; durability still depends on the host storage honoring synchronization. [SQLite WAL](https://www.sqlite.org/wal.html), [synchronous](https://www.sqlite.org/pragma.html#pragma_synchronous)

## 6. Notifications

Use the bot's own identity and the verified owner control chat; never send as the business owner. Disable parse mode and link previews for message content. Do not fetch URLs found in messages. Bound and split full-text output within supported message limits, with stable event/part identifiers.

Modes are ordered `off < event_only < full_text`. A queued job captures its maximum permitted mode; sending uses the lower of that mode and the current setting. A later opt-in cannot expose previously queued content. Recheck connection, scope generation, retained revision and notification setting immediately before every send. Disabling a chat or connection cancels pending jobs for that scope. Already transmitted Telegram messages are outside local purge.

Delivery is at-least-once under ambiguous network success: a crash after Telegram accepts a send but before recording success can cause a duplicate. Stable event labels make repeats recognizable; do not claim exactly-once delivery. Retry transient failures with capped backoff and Telegram retry delays; mark permanent failures visibly. Notifications never block archive commits. Cap pending notification jobs at 1,000; when full, record a content-free missed-notification counter while continuing archival. Job retention never exceeds its referenced archive content.

## 7. Media, storage pressure and cleanup

Stage 2 stores only ordinary supported photo, video, voice and document attachments. Choose one photo size per attachment, keep album IDs as metadata, and do not unpack or execute files. All paths are generated locally, resolved beneath the data directory and opened without following symlinks. Original filenames are untrusted metadata, never paths. Fetch only Telegram-provided file locations through the supported API adapter; redact token-bearing URLs from errors.

Reserve a file budget before starting. If size is absent, reserve the full per-file cap. Enforce actual streamed byte count, download timeout, free-space reserve and total quota. Count temporary bytes and reservations without double-counting committed files. Full queues, oversize files and unavailable files produce explicit media states; they do not discard the associated text.

Download to a temporary file on the same filesystem, flush/sync, then atomically rename to the generated final path and mark ready in SQLite. The filesystem and DB are not one transaction: record the intended final path before download, and reconcile pending rows, partial files, and orphan final files at startup. A crash after rename must result in verification/finalization or cleanup, never an untracked permanent file. Recheck scope generation before finalization.

Account for DB, WAL/SHM, temporary files, media and pending reservations. Reserve room for metadata before admitting media. If text/DB growth exhausts the configured budget or the disk reserve, pause polling and report degraded state locally; do not silently evict fresh messages. Telegram commands may be unavailable while ingestion is paused. The operator must free storage or raise the hard budget; a local read-only status command and container exit/health state must make this recoverable without Telegram. A prolonged pause may exceed upstream retention.

Run retention hourly and on startup in small batches. Expire the entire message and its revisions/media by original creation time; use first observation for unknown originals. Remove associated notification jobs, schedule file cleanup durably, and only report file deletion complete after unlink succeeds. Missing files are an idempotent success. Unlink failures remain visible and retried. Space occupied by SQLite free pages is reusable but not necessarily returned to the filesystem; compaction is an explicit maintenance operation requiring spare space.

`/purge` selects one connection/chat or all local archive content, shows scope and consequences, then requires a nonce-bound owner confirmation. Its first transaction consumes the confirmation, pauses affected capture, increments scope generations, and creates a durable purge operation. Drain/cancel in-flight sends/downloads, then delete rows/jobs and enqueue file cleanup in bounded transactions. Record each phase durably and make it idempotent. Ingestion acknowledges the confirmation after the first transaction; completion is a later status, not a claim that files were already removed. Crash recovery resumes incomplete operations before workers or affected capture can run. Clear pending purge requests for removed scopes. Resume is an explicit owner action after cleanup completes and sets a new capture-start boundary. A timeout-ambiguous notification may already have reached Telegram; no purge can retract that claim.

Archive purge keeps installation identity, settings, paused chat selections and short-lived content-free receipts needed for replay safety. It removes content and associated discovery metadata where no paused selection needs the key. Describe retained administrative metadata in the confirmation. Full uninstall additionally stops the process and removes the data volume and configuration through an operator procedure. Neither operation promises physical erasure of SQLite pages, backups, snapshots or Telegram notifications.

## 8. Operation and security

The future Compose service runs as non-root, with a read-only root filesystem, writable private data volume and bounded temporary directory, no published ports, no Docker socket, dropped capabilities and `no-new-privileges`. Set restrictive file/directory permissions. Enforce memory and process limits. Rotate container logs; do not serialize full exceptions from Telegram clients because URLs may contain credentials.

Logs contain event categories, random operation IDs, counters and sanitized failure codes. Do not log text, captions, file names, tokens, raw payloads or user/chat identifiers. `/status` and local status expose DB availability, last successful poll/commit, pause reason, queue counts and failure counts. `/storage` reports actual usage, reservations, limits and pending deletions. No message excerpts or telemetry in health checks.

Encryption is an operational prerequisite for sensitive deployments: use an encrypted host volume and a maintained backup encryption tool with its key stored separately. SQLite itself is plaintext in this design, and the running process can read it. Encryption at rest does not protect against a compromised live host; no custom cryptography or end-to-end encryption claim.

Migrations are ordered, versioned, transactional where supported, and tested from the previous supported schema. Reject a newer unknown schema. Back up before upgrade; do not automatically downgrade. A failed migration leaves the old usable schema or a documented restore path.

For a consistent backup, stop capture and workers, finish cleanup, create a SQLite snapshot through the backup API, and copy its referenced immutable media into an encrypted backup bundle with schema/version manifest. Resume only after the consistent file set is secured. Do not copy a live `.db` file alone. Restore into a separate directory, verify database integrity, identity and referenced media, then explicitly switch volumes. [SQLite backup API](https://www.sqlite.org/backup.html)

Before restored content is exposed or jobs are sent, require owner review of paused scopes, notification cancellation and the restore's known data-loss window. Old backups can reintroduce purged data and replay old notifications; startup in restore mode cancels restored pending sends and requires explicit capture resume. Secrets and encryption keys are excluded from backups. Token rotation, backup deletion and Telegram notification cleanup need separate operator instructions.

## 9. Delivery and evidence gates

| Stage | Complete deliverable | Required evidence |
| --- | --- | --- |
| 1a: storage and access | Validated configuration, identity binding, schema/migrations, archive transitions, allowlist | Synthetic access matrix; duplicate, edit-before-original, delete-before-original, same message ID across scopes; transaction rollback |
| 1b: connected text prototype | Sequential poller, owner commands, durable notifications, text retention and purge, local status | Crash injection before/after commit and before offset advance; restart replay; fake API timeouts/429; stale confirmation and purge races |
| 1c: reproducible install | Locked dependencies, non-root image, Compose, secret example, installation/upgrade instructions | Clean install and restart; identity mismatch rejection; log/secret checks; real authorized new/edit/delete sequence on a test connection |
| 2: complete archive MVP | Media, quotas, cleanup reconciliation, encrypted backup/restore procedure | Interrupted download/rename, missing size, oversize stream, disk-full, queue-full, expired revisions, cleanup failure, restore without notification replay |
| 3: public readiness | License decision, SECURITY.md with a real private reporting channel, changelog, supported-version matrix, independent review | Access/storage review, reproducible release checks, recovery rehearsal and honest audit status |

Every command and callback needs foreign-user, wrong-chat, absent-sender, disabled-connection and cross-scope tests where applicable. Test no content persistence before authorization, no accidental capture through `/start`, no resurrection after purge/retention, and mode reduction while notifications wait. Test file paths/symlinks, secret-bearing errors, one-process enforcement, and ID discontinuity after a long idle period.

Tests and source review do not substitute for Telegram integration evidence. Real-account tests require a test bot, owner ID, selected test conversation and permission to send test notifications. None of these credentials or live checks exists in this repository yet.

## 10. Remaining implementation choices

The implementer may choose exact function signatures, packaging/test runner, retry constants, and SQL column types within these contracts. Validate supported API fields and dependency compatibility before pinning releases. The owner's license choice, real vulnerability contact, production hosting/encryption setup and live test credentials remain external inputs; they do not block implementing the local text prototype.

The next implementation slice is Stage 1a. Do not create empty media or deployment modules merely to match the planned tree.
