# Manual security review — 2026-11-05

## Scope and method

This is a manual source audit with two independent internal Sol review passes and parent
integration review, not a Codex Security Deep Scan, Daybreak assessment, penetration test,
or independent external certification. The owner requested that Daybreak not be used.
The Deep Scan coordinator was not started. The implementation includes untracked files;
Git-tracked files alone were not treated as the application. Existing edits were preserved.
No commit, push, publication, real-archive purge, or test message to a third party occurred.

Trust boundaries: Telegram API and correspondents supply untrusted events; only the configured
owner's private bot chat controls the service. Business connection identity is separately
verified. Archive queries, jobs and notifications cross authorization boundaries; the SQLite
owner thread and external-action barrier coordinate them with cleanup. Media paths and backup
bundles cross filesystem boundaries. The OS administrator, bot token, active Telegram account,
and running process remain trusted. A compromised host can read plaintext archive data.
Encryption protects backup confidentiality but does not authenticate its sender.

## Confirmed findings and fixes

### H-01 — Medium: retention cleanup could be reversed by a later edit

Prerequisites: a message was captured, finite retention deleted it, then the owner increased
retention or selected `forever`. A correspondent edits the old Telegram message. Its original
creation time still exceeded the old capture boundary, so ingestion recreated a revision.
Impact: deleted archive content could reappear, contrary to the cleanup boundary contract.

Affected: `maintenance.py:retention_batch`, `storage.py:select_chat`, `resume_all`, and
automatic chat activation. Synthetic reproduction: capture at time 101, expire with one-day
retention at 86502, switch to forever, submit an edit carrying original creation time 101.
Before the fix the revision count returned from zero to one.

Fix: advance durable global and per-chat capture floors in the retention transaction;
subsequent activation/resume preserves per-chat floors. No schema change or real data cleanup.
Regression: `test_retention_cleanup_cannot_be_reversed_by_later_edits` covers longer finite
retention, forever, restart, and admission of a fresh eligible message.
Limitation: prior retention deletions performed before this fix have no stored deletion floor.
An extreme clock rollback followed by global resume can lower the unknown-chat global floor;
known chat floors stay monotonic. Stable host time remains an operating prerequisite.

### H-02 — Medium: stale connection lookup could block all archive operation

Prerequisites: a stored historical Business connection is rejected by Telegram with Bad Request.
Refreshing all stored connections raised at that entry, preventing startup or aborting an
owner archive command before other valid connections were checked.
Impact: availability loss for otherwise authorized scopes, without a demonstrated disclosure.

Affected: `access.py:ConnectionCache._lookup`, `telegram.py:AiogramTransport._request` and
`get_business_connection`; consumers include runtime startup and archive-command refresh.
Fix: map Bad Request only for connection lookup to an unavailable-connection result, cache it
as disabled, and let normal storage verification cancel that scope's work. Global token errors
and transient network errors are not converted to successful authorization.
Regression: synthetic missing connection between two healthy connections; healthy scopes
remain verifiable and the missing scope cannot authorize. No real Telegram rejection was induced.

### H-03 — Medium: notification could use authorization that expired during DB work

Prerequisites: DB work delays notification assembly beyond the connection TTL; access changes
during that delay. The worker checked before assembly but sent without a post-query TTL check.
Impact: a content-bearing notification could be sent using expired permission evidence.

Affected: `notifications.py:NotificationWorker.run_once`.
Synthetic reproduction: a one-second TTL, delayed `_part`, and revoked fake connection still
produced one text send before the fix. Fix: reauthorize after assembly, cancel on revocation,
and reject verification that has already expired again before sending each part. The shared
barrier remains held. Regression uses fake transport and synthetic content only.
Limitation: remote revocation can still occur inside the documented TTL or during an in-flight
network send. Already accepted Telegram sends cannot be retracted by local cleanup.

### H-04 — Medium: unbounded tar header materialization before restore validation

Prerequisites: operator restores an attacker-controlled encrypted bundle, or the backup store
is compromised and an attacker knows the public age recipient. `tar.getmembers()` accumulated
all headers before checking them. A synthetic 20,000-entry tar used about 9.6 MB of Python
allocations for headers alone; the permitted input size allowed far larger header counts.
Impact: memory exhaustion during recovery, not demonstrated code execution or path escape.

Affected: `backup.py:create_backup`, `restore_backup` and tar metadata parsing.
Fix: stream members, check duplicates/count/size before extraction, limit the manifest to 1 MiB,
limit tar metadata records to 64 KiB, and reject GNU sparse map parsing. Creation rejects bundles
that exceed the same 10,000-member/manifest limits instead of producing unrestorable backups.
Regression: excess member count, oversized PAX/manifest, sparse metadata, traversal, symlink,
hardlink, FIFO, duplicate member, total-byte overflow, and hash mismatch. Real age round trip
also passes. The limits are deliberate: very large numbers of tiny attachments can reach the
backup manifest limit before the 10 GiB storage ceiling; failed backups must trigger monitoring.

### H-05 — Medium: healthcheck memory caused live container OOM restarts

Prerequisites: Linux AMD64 runtime with the configured 256 MiB container limit and periodic
`histoire status` healthchecks. The offline CLI imported the entire Telegram/aiogram stack.
On the actual VM its import peak was 173,056 KiB while the running bot used roughly 154 MiB.
Concurrent status execution exceeded the cgroup limit: five Docker OOM events were observed
and the first container restarted four times. The archive remained intact.

Affected: `__main__.py` import boundary; container healthcheck and host observer callers.
Fix: import the Telegram transport exception only in the `run` branch and retain its sanitized
run-specific error handling. Offline status/backup/restore no longer import aiogram/aiohttp.
Measured offline import peak fell to 31,348 KiB on the same VM. No memory-limit increase.
Regression: fresh subprocess asserts offline CLI does not load either network stack; Linux
status/restart and final integration checks validate the actual deployment behavior.

## Runtime and dependency hardening

The Docker base changed from Python 3.13.11 to 3.13.18, pinned to OCI index digest
`sha256:413041be39649714885528a06586416279db85744b6dcdf290af0ae557d782f6`.
The [official release](https://www.python.org/downloads/release/python-31318/) documents TLS
trust and standard-library security fixes. Application dependencies and `uv.lock` did not change.
All 30 public locked package/version pairs were queried against OSV on this date; no matching
advisories were returned. This is database coverage, not proof of absence of vulnerabilities.
The primary [aiohttp advisory](https://github.com/aio-libs/aiohttp/security/advisories/GHSA-cq5v-8q36-5273)
affects versions through 3.14.2; the lock uses 3.14.5. The aiogram upstream advisory page was also
consulted. No correspondence, token, configuration identity, or archive was submitted for analysis.

## Coverage

| Pass | Reviewed surfaces | Evidence |
| --- | --- | --- |
| Access/privacy | access, telegram, events, commands, archive, notifications, runtime | Source review, synthetic access/revocation/ordering/pagination tests, two fixes, cross-review |
| Storage/recovery | storage, migrations 001–005, maintenance, media, quota | Source review, retention reproduction, crash/replay/purge/quota tests, cross-review |
| Filesystem/operations | filesystem, config, backup, CLI, Dockerfile, Compose, ignores | Parent review plus second reviewer, hostile restore tests, locked package builds, container tests |
| Deployment | deploy scripts, host monitor, backup restart trap, systemd units | Independent review, synthetic observer/failure tests; live evidence in deployment runbook |

The review included owner/wrong-chat/business-command gates; composite identity; connection
refresh and TTL; SQL parameters and bounded queries; pagination; commit-before-offset; duplicate
receipts and reordered events; cleanup/send/download barriers; capture pause persistence; symlink
and traversal checks; download actual-byte limits; backup integrity; schema rejection; secret-free
Docker context; and non-root, read-only, capability-dropped containers with no application ports.

Filesystem protection assumes an exclusive private owner directory. No claim is made against a
same-UID or root attacker replacing ancestors/hardlinks concurrently. Ready media recovery checks
size, not continuous content hashes; silent equal-size disk corruption is not automatically detected.
Backups and previously delivered Telegram notifications can retain content after logical purge.

## Verification ledger

Local final run: 209 tests passed, including the enabled container test; Ruff, mypy,
wheel/sdist build and `git diff --check` passed. Real `age` encryption/decryption was enabled.
Docker initially timed out fetching metadata; a later retry built successfully. Final checks
used the current source and pinned Python image. Server verification and cutover are recorded
separately so synthetic tests are not mislabeled as live Telegram behavior.

No critical/high application finding was confirmed in these passes. That is not an absolute
security guarantee. Live command/edit/delete/media smoke tests were deferred at the owner's
request; only synthetic tests and operational Telegram connectivity checks are authorized now.
