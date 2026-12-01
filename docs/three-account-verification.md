# Three-account verification — 2026-11-08

## Completed locally

- Full test suite with the built container enabled: **248 passed, zero skipped**.
- Ruff and mypy passed.
- Production Dockerfile built successfully for Linux/ARM64 in a separate Colima profile.
- The parameterized fake-transport runtime test covers both two and three accounts,
  matching peer/message IDs, edits, deletions, search/history/export, unauthorized commands,
  per-owner notifications, and restart/replay without duplicated revisions.
- An additional three-account run inside the production container verified separated
  persisted revisions, per-owner exports and deletion notifications, database integrity,
  and persistence after container replacement. It used synthetic content only, UID 10001,
  a read-only root filesystem, no network, dropped capabilities, a 256 MiB memory limit,
  and a disposable volume. The volume was removed after the test.
- The dedicated test VM was stopped after verification; the active Docker context was
  not switched.

## Deployed server verification

- The existing server now runs one multi-account poller with three explicitly allowed owners.
- The original archive was copied offline and verified against the stopped source before
  startup; its records and settings were preserved. Two new archives were initialized.
- The native Linux/AMD64 production image is pinned by its immutable image ID.
- The container memory limit is 768 MiB. Observed usage after deployment was approximately
  160 MiB, with all three local health checks passing and no automatic container restarts.
- The encrypted pre-migration backup was uploaded, restored separately, and checked for
  database integrity and matching archive counts. Original server data remains available
  for rollback.
- The scheduled backup service successfully created and uploaded three encrypted account
  backups. The host monitoring service also completed successfully.
- Final readback confirmed one existing active connection with notifications enabled.
  The two new profiles have no active connection and notifications are not enabled yet.

## Live acceptance is pending

Use the deployed bot; do not start the earlier local onboarding launcher or a second poller.
Connect the two remaining accounts and explicitly restrict Telegram's bot access to test
chats. Each account must send `/start` to the bot before notifications are enabled.
The server preserves the existing retention and notification settings: no automatic expiry,
full-text notifications, ordinary media up to 10 MiB, and a 10 GiB budget per account.

For three own accounts A, B and C, a controlled test can use this directed chat selection:

| Account whose archive is tested | Only enabled peer | Sender | Synthetic marker |
| --- | --- | --- | --- |
| A | C | C | `HISTOIRE_TEST_A` |
| B | A | A | `HISTOIRE_TEST_B` |
| C | B | B | `HISTOIRE_TEST_C` |

This avoids mistaking legitimate copies of a conversation shared by two connected accounts
for cross-account leakage. On each enabled path:

1. Send the marker, then edit it and delete it for both participants.
2. Verify the appropriate receiving account gets the edit/delete notification.
3. Run `/search`, `/history`, and `/export` from that account; verify only its enabled
   conversation's marker is returned.
4. Repeat with a small synthetic file. Verify media notification and archive separation.
5. Arrange a controlled server restart and verify persistence and no duplicate archive revisions.
6. Disable one test connection; verify its events stop while the others continue.
7. Test a purge confirmation from another owner: it must be rejected. Only purge the
   isolated synthetic archive, never an existing real installation.

None of these live steps are marked complete yet. Successful local and container tests do
not establish Telegram-side permissions, live connectivity, or deployed-host security.

## Own-message deletion alerts follow-up

Schema 6 retains the sender of newly archived messages and adds the per-account command
`/settings own_deletions off|on` (default: `on`). Disabling it suppresses deletion alerts
for messages authored by that account, including queued alerts; archival continues.
The delivery worker rechecks the setting before disclosure. Unknown senders, including
pre-upgrade messages, retain their previous notification behavior. Telegram does not
identify the deletion actor.

The server was upgraded after fresh encrypted backups. Offline migration verified
database integrity and unchanged message/revision counts for all three profiles.
Only profile B has own-message deletion alerts disabled. The container returned healthy
with no automatic restarts. Profiles B and C are connected; A is still unconnected.
Local regression tests, the available full suite, Ruff, and mypy passed. The optional
local container test was skipped in this follow-up; the native production image was
built and its offline CLI checked on the server. A real Telegram deletion exercising
the new filter remains pending.

## Inline settings follow-up

- Added inline menus for all four existing settings, scoped to the current account.
- Regression coverage includes cross-owner and malformed callbacks, sender/chat/context
  checks, explicit idempotent changes, read-only navigation, retention confirmation,
  and keyboard delivery/editing with callback acknowledgement.
- Local suite: 277 passed, one optional container test skipped. Ruff and mypy passed.
- A native server image was built and its offline CLI verified. Fresh encrypted backups
  and a recoverable offline data copy were made before replacement. No schema migration
  was required; existing settings were preserved.
- The initial 30-second health wait expired; subsequent independent Docker inspection
  confirmed a healthy, running container with zero automatic restarts.
- Telegram client rendering and real user clicks remain unverified; no usable Telegram
  client was exposed through the computer-use tools in this session.
