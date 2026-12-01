# Private installation and recovery

l’histoire automatically archives accessible private Telegram business chats for one configured owner.
It cannot recover messages never received, secret chats, or events expired upstream.
All user commands and notification destinations are restricted to the owner's direct bot chat.
Use an encrypted local filesystem. The SQLite database and downloaded files are plaintext
while the host is running. No public port or telemetry service is needed.

## Requirements

- Linux Docker Engine with Compose v2; a local filesystem for the data volume.
- A Telegram bot connected to the owner's Telegram Business account, with appropriate
  Telegram-side recipient permissions. A bot token alone does not grant chat access.
- Numeric owner ID, obtained independently; never infer the owner from incoming messages.
- For operator backups: `age` and `age-keygen` installed separately (tested with 1.3.2).

Capture is automatic; Telegram connection permissions determine accessible chats.
By default media is disabled, notifications event-only,
retention 30 days, budget 1 GiB, free-space reserve 256 MiB, per-file limit 10 MiB.
New chats on verified owner connections start with their first eligible event. There is no
history scan: messages created before automatic capture activation are excluded. Explicitly
paused chats stay paused across restarts. New connection IDs are verified before capture.
The installation bot's own private chat is always excluded, even when Telegram grants
access or a stale local selection exists. Startup deselects that scope and cancels pending
notifications/downloads; previously archived data is preserved under ordinary retention.

## Docker setup

1. Copy `config.example.toml` to `config.local.toml` and set `owner_id`.
2. Create `secrets/bot-token` containing only the token. Do not paste it into a command,
   commit it, or put it in TOML. Mounting a file keeps it out of process arguments.
3. Make the secret readable by container UID 10001 and no other untrusted user. On Linux,
   bind-mounted Compose secrets retain source ownership; for example set group 10001,
   mode 0640, and directory permissions permitting that group to traverse. Do not use
   world-readable token files. Keep the configuration readable by the same UID.
4. Run `docker compose build`, then `docker compose up -d`.
5. Check `docker compose ps` and `docker compose exec histoire histoire status --config /config/config.toml`.

The image runs UID/GID 10001, with a read-only root, private writable named volume,
bounded `/tmp`, no capabilities, no published ports, and no Docker socket. Runtime files
use mode 0600 and directories mode 0700. Image builds install exactly `uv.lock` versions.
The image intentionally does not contain backup private keys or an `age` executable.

An active Telegram webhook is rejected. Remove it deliberately using the operator's
Telegram tooling without dropping pending updates before starting polling. Never run two
instances on one bot; a polling conflict is fatal. The data-directory lock also rejects
multiple local instances, including simultaneous offline backups.

## Local development

Install Python 3.13.18 and uv 0.13.4, then:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked ruff check .
uv run --locked mypy
uv build
```

For native execution, use a private local TOML file with paths such as
`token_file = "secrets/bot-token"` and `data_dir = "data"`; relative paths resolve beside
the TOML file. Run `uv run --locked histoire run --config config.local.toml`.
The offline `status` subcommand never reads the token or contacts Telegram. It returns
nonzero for a stopped/stale/degraded runtime, missing DB, identity mismatch, or pressure.
A stopped but intact archive is expected to report nonzero.

## Owner commands

- `/start`: establish the owner's notification destination and show capture state.
- `/chats`: list recently observed private chat IDs on verified owner connections.
- `/chats resume all`: explicitly resume automatic capture after global purge or restore;
  this also resumes known paused chats and starts capture at the next full second.
- `/chats pause CONNECTION CHAT_ID`: pause capture and cancel queued work.
- `/chats resume CONNECTION CHAT_ID`: explicitly resume after cleanup, with a new boundary.
- `/settings notifications off|event_only|full_text`: queued jobs can become less revealing;
  later opt-in never increases a job's original disclosure ceiling. In `full_text`, edits
  show saved versions as `old text → new text`; the owner's own edits are excluded
  from the archive and notifications. Notification headers include the event date/time
  in UTC: Telegram edit time for edits, local observation time for deletions. Deletions show saved text and then upload locally
  retained photo, video, video note, voice or document files. Media that did not finish
  downloading delays delivery; rejected/unavailable files are reported without pretending
  they were recovered.
- `/settings media on|off`: apply to future attachments; cancelled work is not resurrected.
- `/settings retention DAYS|forever`: 1–3650 days, or no age-based expiry. The local
  TOML equivalent is `retention_days = 0`. Switching back to days can delete older content;
  the disk budget still applies and pauses ingestion when full.
- `/status`: archive counters, paused chats, active purges and delivery failures.
- `/search QUERY`: search saved text/captions across revisions, including deleted messages.
  Follow the next-page command shown in results; matching is literal and case-insensitive.
- `/history REVISION_ID`: show versions of the message referenced by a search result.
- `/export`: download UTF-8 JSONL containing revisions, dates, deletion status and media
  metadata. Follow `/export after REVISION_ID` for subsequent pages. Each page is bounded
  to 100 revisions / 1 MiB; media bytes are not included. Use encrypted backup for a full
  database-and-files copy. Exports sent to Telegram are outside subsequent local purges.

- `/storage`: media accounting and pending file deletion; local status reports disk usage.
- `/purge all` or `/purge CONNECTION CHAT_ID`: display exact scope and a five-minute nonce.
- `/purge confirm NONCE`: consume once, pause scopes, and start durable cleanup.

Archive reads require the owner's private bot chat, freshly verified owner connections,
active scopes, retention eligibility and no active purge. Paused or disabled scopes are
excluded; globally paused archives do not disclose content. Search/history output uses
short previews; JSONL preserves full saved text. Search scans at most 1,000 revisions
per window and provides a continuation even when that window contains no matches.
Exceptionally expensive SQL is interrupted with a safe error. Export pages reflect the archive at request time,
not a frozen snapshot; use offline encrypted backup for a consistent snapshot.

Business messages containing command-looking text never control the bot. Commands use
plain text rather than a web UI. Callback confirmations also require the owner/private-chat
check and a valid nonce. Previously sent notifications are outside local purge.

After a single-chat purge, resume it with `/chats resume CONNECTION CHAT_ID`. Global purge
and restore block all capture, including unknown chats, until `/chats resume all`.
Explicit resume begins at the next full second to exclude same-second pre-purge messages.
Edits of messages created before the capture boundary,
retention, or a resume boundary cannot reconstruct old content. Unknown deletions create
silent metadata-only tombstones in active selected scopes; they contain no recovered body.
Purge preserves identity, settings, paused selections and eight-day replay receipts.
Completed operation metadata expires after 24 hours; completed file-cleanup records are pruned.
It is logical deletion, not secure physical erasure of filesystem pages or snapshots.

## Storage pressure and failures

The total quota counts SQLite, WAL/SHM, temporary files, media, and remaining reservations.
Polling pauses under pressure instead of evicting fresh content. Local status remains
available; Telegram commands may not arrive until the operator frees space or raises the
configured hard budget and restarts. A long pause can exceed Telegram's event retention.
SQLite free pages can be reused but do not immediately reduce the database file's size.
Do not delete DB/WAL files or perform live manual compaction.

Notifications retry transient errors with bounded delays. Ambiguous network success may
produce a duplicate notification. Failed deliveries remain visible in
status and never discard the archive. Pending jobs are bounded; overflow increments a
missed-notification counter. No exactly-once delivery or archive completeness is promised.

## Encrypted backup

Stop the service gracefully first. Capture and workers must be stopped; the exclusive
lock rejects a live instance. Start the runtime to finish any pending cleanup before backing
up. Native operator commands use the same Python package, with `age` on PATH:

```sh
age-keygen -o /secure/separate-location/histoire-key.txt
age-keygen -y /secure/separate-location/histoire-key.txt
histoire backup --config /secure/operator.toml --output /backups/archive.age --recipient age1...
```

For Docker, stop Compose and access the data volume using an operator-managed local mount
or a trusted maintenance container that has this package and `age`. Point operator TOML at
the mounted volume; owner identity must match. Never copy a live `archive.db` alone.
The backup uses SQLite's backup API, then copies only referenced ready media, records sizes
and SHA-256 digests, and encrypts a tar bundle. Plaintext staging is private and cleaned on
success or handled error; a host power loss can leave staging directories for operator cleanup.
Keep private keys separately. The recipient is public and can be saved as `backup_recipient` in TOML; `--recipient`
overrides it. Private keys must remain separate.

## Restore and upgrade

```sh
histoire restore --archive /backups/archive.age --destination /new/private-data \
  --identity-file /secure/separate-location/histoire-key.txt --max-bytes 1073741824
```

The destination must not exist. Restore rejects paths, links, excess bytes, hash mismatches,
unknown schemas, DB corruption, identity inconsistencies and missing referenced media.
Restore accepts only the exact shipped migration schemas: operator-added indexes, triggers,
views, or altered constraints are rejected. SQLite validation has a 120-second execution
budget; exceptionally large valid archives may require offline investigation if interrupted.
All restored scopes remain paused and pending notifications are cancelled. Review snapshot
age, owner/bot identity and selected scopes before deliberately switching the data volume.
Old backups can reintroduce purged content. Resume explicitly with `/chats resume all`.
Tokens and keys are excluded; provision the token separately for the same bot identity.

Deployment of this public source uses a private companion repository with an SSH workflow:
manual dispatch, a green-CI gate, an encrypted pre-deploy backup, a health gate, and automatic
source/container rollback. Its secrets and server paths stay out of this repository.

Before upgrading, stop and take a tested encrypted backup. Keep the old image and volume
until the new image's status and a recovery rehearsal pass. Unknown newer schema versions
are rejected; do not downgrade an existing database. The current schema is version 9. Version 9 allows view-once notifications. Version 8
adds priority download of view-once media captured from replies. Version 7 adds stickers and
preserves the media sequence high-water mark. Version 6 records senders for new messages and
adds per-account own-message deletion notification preferences. Version 5 allows indefinite
retention (zero days). Version 4 adds durable automatic capture policy; version 3 adds scoped
chat display labels. Upgrading from version 1 preserves archive rows and
adds video notes plus persisted notification delivery progress. Migration failures roll back
to the prior schema. Restore accepts v1-v9 snapshots; a restored v1 archive migrates on
its next startup.

Full uninstall requires stopping the service and deliberately removing the data volume,
configuration, secrets, backups and snapshots as appropriate. `docker compose down` alone
keeps the named volume. No destructive uninstall command is automated here.

## Verification boundary

The Docker image pins Debian's SQLite package to `3.54.1-2` to cover fixes not yet
available in Debian 13. A separate build stage downloads that package using signed Debian
indexes; the runtime has no sid repository enabled. This override needs maintenance: when
updating it or the base-image digest, run the container test, backup/restore tests and an
image vulnerability scan on each deployed architecture. A missing pinned package must fail
the build rather than fall back to an older version. Direct host installations must update
their own SQLite library; installing the l’histoire Python package does not do that.

Keep the supplied nonroot user, read-only root, dropped capabilities and no-new-privileges
settings. The image removes unused mount/nsenter/infocmp commands and SUID/SGID bits, but
some system libraries remain subject to conditional mitigations rather than upstream fixes.
See the [per-CVE assessment](security-release-review-2026-11-08.md#follow-up-individual-assessment-and-remediation).

See [implementation acceptance](implementation-status.md) for current checks and limits.
Tests use synthetic content and fake Telegram transports. No real Telegram send or account
verification is part of the current authorized cycle. Internal agent review is not an
independent external security audit. The source is public under the AGPL-3.0 License; a
successful local build still does not certify a particular host or deployment.


Notification text uses Russian event titles and the peer username, or profile name when
no username is available. Message IDs, observation timestamps and internal event numbers
are hidden. Multi-part text retains only its part counter. The Bot API profile name may
differ from the name saved in the owner's contacts. Successful text/media parts are checkpointed, so a later file retry
resumes at that file. Ambiguous acceptance can still duplicate the current part. Deleted
video notes are sent as video notes; no historical video note can be recovered if it was
received before video-note archiving was enabled. View-once (self-destructing) media is captured
only when you reply to the message before opening it: Telegram re-delivers the hidden attachment
inside that reply, and the download is queued ahead of ordinary media. Open it first and the copy
is lost. `full_text` now permits attached saved media too;
use `event_only` to keep notification content out of Telegram.
