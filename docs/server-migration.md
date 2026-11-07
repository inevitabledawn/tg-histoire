# Server migration

This procedure is provider-independent. Replace example host and path placeholders in your
private operator notes. Do not commit hostnames, project identifiers, token copies or archives.

## Prepare

1. Choose a compatible Linux host and a verified immutable image. Review its network and disk
   configuration. Keep the new bot process stopped.
2. Confirm access to the old host, the bot token and the separate age recovery key. Use the
   existing public recipient; do not move its private key onto the server.
3. Select a private staging directory with enough space for an encrypted backup and restore.
   Use mode 0700 for directories and 0600 for private files.

## Stop and snapshot the source

Disable the source's backup and health timers, then wait for any active backup to finish.
Acquire the same operations lock used by backups before stopping Compose. Do not kill a backup
or copy a live SQLite database without its journals.

```sh
sudo -i
set -euo pipefail
umask 077
cd /opt/histoire
systemctl disable --now histoire-backup.timer histoire-health.timer
exec 9>/run/lock/histoire-operations.lock
flock -x 9
docker compose stop -t 60 histoire
test -z "$(docker compose ps --status running -q histoire)"
```

Use the [offline encrypted backup procedure](operations.md#encrypted-backup), with a unique
output filename. If pending cleanup prevents backup, resume only the old instance to complete
cleanup, then repeat the stop/snapshot sequence. Preserve failed-attempt files and both archives.

Transfer the encrypted backup over an authenticated channel. Provision the token separately
through a private authenticated channel; never put it into a shell argument or a source archive.
Verify the transferred encrypted file's digest against the source obtained over that channel.
A checksum supplied by an untrusted sender is not proof of backup origin.

## Restore the destination

Restore into a new directory using the operator-installed application and age:

```sh
histoire restore --archive /private/transfer/archive.age \
  --destination /private/restored-data --identity-file /secure/backup-key.txt
```

Set `--max-bytes` to the intended restore budget if the default 1 GiB is insufficient. Allow
space for temporary decrypted data. Review restored identity, snapshot age and media. Capture
remains paused and queued deliveries are cancelled. Use a freshly reviewed configuration for
the same owner/bot, pointing to the restored directory. For Docker, give the container UID 10001
access only to its data and required configuration/token files.

## Cut over exactly once

Confirm the old process is stopped and timers remain disabled. If the old host is unreachable,
stop it through the provider before starting the destination. Then start exactly one destination
instance and verify status, polling freshness, restart behavior and absence of polling conflicts.
Only after reviewing the snapshot, issue `/chats resume all` in the owner's direct bot chat.
This establishes a new capture boundary; it does not retrieve expired or historical messages.

Re-establish encrypted off-host backups and independent monitoring. Download a new backup and
rehearse its restore before accepting the migration. Adapt the Google Cloud-specific deployment
examples when using another provider. Do not copy cloud access tokens or personal logins.

## Rollback

Before destination capture begins, a rollback may resume the preserved source after confirming
the destination is stopped. After destination capture begins, stop it and preserve its newer
state first. Take and verify a current backup, restore it into a separate directory on the old
host, and switch deliberately. Never overwrite either original or silently resume a stale copy.

Retire old cloud resources only after separate authorization and successful recovery checks.
Temporary files containing credentials must stay private and be removed after their authorized
use. Keep the verified encrypted backup, original data and separate recovery key.
