# Server operations

This is a deployment template, not a record of the maintainer's installation. Keep actual
host/project identifiers, billing information, archive statistics and recovery locations in
private operator records outside the public repository.

## Installation boundaries

Use one Linux host with an explicitly configured owner or allowlist of your own accounts.
Multi-account mode shares one bot and process, with one archive per owner; see
[multi-account operations](multi-account.md). Follow [installation](operations.md) first.
The container runs as UID/GID 10001 with a read-only root and no published application ports.
Keep the data directory private and provision the token separately. Pin the built image digest
in the server's private `.env`; never store credentials in the image or Compose arguments.

`deploy/compose.yaml` assumes an operator-managed installation under `/opt/histoire` with
`data/`, `config.toml`, `secrets/bot-token` and `.env`. Private configuration must be readable
by UID 10001; data directories use mode 0700 and private files mode 0600.

## Routine checks

Run these commands on the selected server, after confirming the installation path:

```sh
cd /opt/histoire
sudo docker compose ps
sudo docker compose exec -T histoire histoire status --config /config/config.toml
sudo docker compose logs --tail=50 histoire
```

`status` is offline and reports counters and health without reading the bot token. A container
healthcheck alone does not restart an unhealthy process. Monitor both unhealthy status and a
missing host heartbeat. Do not publish operational output or archive counts in issue reports.

## Optional Google Cloud automation

The files in `deploy/` are optional Google Cloud examples, not portable VPS defaults.
`backup.sh` expects root-owned `operations.env` with a public `BACKUP_RECIPIENT` and a
`BACKUP_BUCKET`, an immutable `HISTOIRE_IMAGE` in `.env`, Docker, flock, gcloud and an age binary
compatible with the maintenance container. These environment files are shell input: only the
trusted administrator may modify them. `health.py` expects a private `monitor.json` with a
`project` key and uses the VM's metadata identity. Do not copy a personal cloud login onto the VM.

Grant only the required bucket-scoped creation/read/list permissions and metric-write access.
Default-deny inbound traffic for the selected host; on GCP, allow SSH only through IAP
with higher-priority targeted rules. Check effective rules: a broad default-network SSH
allow rule can defeat the intent of a narrower allow rule. Never expose the archive or
Docker socket over a public port.

Configure bucket retention/lifecycle, network ingress, external absence alerts and notification
channels for the actual deployment. Validate effective permissions and test alert delivery.
The checked-in scripts do not provision those resources or enforce a cloud spending cap.

Install the systemd service/timer files only after adapting and checking these inputs. The
backup job stops writers, takes an encrypted offline snapshot and restarts on ordinary failure;
its operations lock must also be used for operator restart. For example:

```sh
sudo flock -x /run/lock/histoire-operations.lock \
  docker compose --project-directory /opt/histoire restart -t 60 histoire
sudo systemctl start histoire-backup.service
sudo systemctl show histoire-backup.service -p Result -p ExecMainStatus
```

## Recovery and migration

Keep age private keys separately from the server and backups. Maintain an encrypted copy
outside the host and account failure domain. Rehearse [restore](operations.md#restore-and-upgrade)
into a new directory and check identity, integrity and media before accepting a backup policy.
Never start the rehearsal instance while the original is polling.

Use the [migration procedure](server-migration.md) for a host change. Preserve the latest data
before rollback; a stale original archive is not a safe replacement for newer captured messages.
Review provider costs and retention in private operator records. Source tests do not establish
that a particular server, cloud account, backup schedule or alert channel is working.
