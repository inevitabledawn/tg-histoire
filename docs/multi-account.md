# One bot for your own accounts

Experimental local implementation. One Telegram bot polls updates for an explicit list
of your accounts. Each account has its own archive and uses the same bot's private chat
for commands. There is no head bot, public signup, or shared archive view.

## Start a separate test installation

1. Use a separate test bot with account automation enabled. Do not run another poller
   with its token, including an existing single-account or fleet installation.
2. Copy `examples/multi/config.example.toml` to `config.local.multi.toml` in the project
   root. Enter the numeric IDs of your accounts in `owner_ids` (one to ten distinct IDs).
3. Save the bot token in `secrets/bot-token`; restrict the file to your user. Paths in
   the configuration are relative to the configuration file. Keep this file private.
4. Connect that same bot from each account using Telegram's account automation settings,
   selecting which chats it may receive. Send `/start` to the bot **from each account**;
   this enables notifications to that account's private bot chat.
5. Start the local runtime with the existing development environment:

```sh
uv run --locked histoire run-multi --config config.local.multi.toml
```

The command holds a root lock and a lock for every archive. It creates:

```text
data/multi/accounts/<owner-id>/
  archive.db
  media/
  health.json
```

Use a new data root. The command rejects a root containing a single-account `archive.db`.
It does not migrate old archives, replace running bots, or copy private data. Existing
`histoire run --config ...` installations keep their configuration format and commands.

## Account boundaries

- A command must come from an allowed owner in that owner's private chat with the bot.
  There is no command parameter that grants access to another account.
- Business events are routed using the owner returned by `getBusinessConnection`, not
  the correspondent's chat ID or the owner claimed by an update. Telegram documents
  the connection's owner and enabled state in
  [BusinessConnection](https://core.telegram.org/bots/api#businessconnection).
- Connection bindings are persisted in the destination archive before acknowledgment.
  A previously bound connection cannot silently move to another configured account.
  A conflicting binding across archives stops startup.
- Each archive retains its own identity checks, SQLite transactions, receipts, media,
  settings, quotas, purge confirmations, and notification queue. The global polling
  offset advances only after the selected account commits. Replayed updates are deduplicated.
- Workers and archive queries recheck connection access with the existing bounded cache.
  Connection updates invalidate all account caches. Revoked access can remain cached until
  the configured TTL if Telegram has not delivered a connection update yet.

## Operational limits

This is logical isolation in one trusted process, not an OS security boundary. The host
user and process can access every archive. A leaked shared bot token or compromised
runtime affects all connected accounts. Use this only for your own accounts.

There is one polling stream. Storage pressure in any account pauses ingestion for all
accounts; a storage retry blocks the current update and a fatal worker failure stops
all workers. This deliberately avoids acknowledging uncommitted events. Telegram's
update retention still applies during prolonged outages. Disk budgets are per account;
reserve capacity for their sum and filesystem overhead.

Check every account without loading the bot token:

```sh
uv run --locked histoire status-multi --config config.local.multi.toml
```

The command fails if any account is unavailable, stale, paused by storage pressure, or unhealthy.
For encrypted backup, create a private **single-account** config with
`owner_id`, the same `token_file`, and `data_dir` pointing to that account's directory.
Use the existing `backup` command (`status` also works for an individual account). Stop the shared runtime before an offline
backup. Restore into a separate directory and follow the existing paused-restore procedure.
Do not launch the single-account `run` command while the shared bot is running.

No automatic migration, deployment, or live multi-account validation is included.

## Server operations

`deploy/compose.multi.yaml` is an explicit Compose override: copy it beside the server's
`compose.yaml` as `compose.override.yaml` after preparing a multi-account configuration and
separate per-account data directories. It selects `run-multi`, uses `status-multi` for health,
and sets a 768 MiB container memory ceiling. Confirm host capacity before using that ceiling.

The host health observer detects `owner_ids` in its configuration and checks every account.
For scheduled backups, create private `account-configs/A.toml`, `B.toml`, etc. with the same
owner-specific configuration described above. `deploy/backup.sh` stops the shared runtime
once, backs up every configured account separately, restarts the runtime even on failure,
and uploads all successful batch outputs before updating the backup success marker.
Without `account-configs/`, the original single-account backup path remains supported.
An empty account-config directory is rejected. Keep these files synchronized with the
allowlist; otherwise a newly added account will not be covered by scheduled backups.

Existing single-account archives need an explicit offline migration and rollback copy.
Changing `owner_ids` alone does not relocate a database or transfer ownership. Never run
two polling processes for the shared token.

## Account-local settings menu

Use `/settings` or `/menu` in the owner's private bot chat. Inline buttons cover
notification content, media capture, own-message deletion alerts, and retention.
Text commands remain supported. Finite retention choices show a deletion warning
and a confirmation button before applying the value through the existing handler.

Every callback must pass the same sender/private-chat/business-context authorization
as commands, then match the current owner embedded in the callback and a closed
action/value vocabulary. The owner is selected from the authenticated sender, never
from callback data. Buttons use explicit values, not toggles; duplicate updates are
handled by existing receipts. Old buttons retain their explicit meaning and cannot
select another account. Confirmation is an accidental-click safeguard, not an extra
authorization role: an authenticated owner can still use the equivalent text command.

Menu delivery updates the originating message only in the verified owner's chat.
If that message was deleted, a fresh menu is sent to the same owner. Settings views
contain no archive text or other accounts' settings.

The settings home view separates a compact current-state summary from short navigation
buttons. Submenus show the active choice with a check mark. Retention presets are grouped
separately from bounded one-day/thirty-day adjustments; cancellation and application
remain distinct on the confirmation screen.
