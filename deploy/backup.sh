#!/bin/bash
# Stop all archive writers before taking the encrypted snapshot; always restart on failure.
set -euo pipefail
umask 077
cd /opt/histoire
exec 9>/run/lock/histoire-operations.lock
flock -n 9 || exit 0
source ./operations.env
source ./.env
stamp=$(date -u +%Y%m%dT%H%M%SZ)
configs=(config.toml)
if [[ -d account-configs ]]; then
  shopt -s nullglob
  configs=(account-configs/*.toml)
  [[ ${#configs[@]} -gt 0 ]] || exit 1
fi
names=()
restart() { docker compose up -d >/dev/null; }
trap restart EXIT
docker compose stop -t 60 >/dev/null
for config in "${configs[@]}"; do
  label=$(basename "$config" .toml)
  name="scheduled-${stamp}-${label}.age"
docker run --rm --network none --read-only --user 10001:10001 \
  --cap-drop ALL --security-opt no-new-privileges --memory 256m \
  -v "$PWD/data:/data" -v "$PWD/$config:/config/config.toml:ro" \
  -v "$PWD/backups:/backups" -v /usr/bin/age:/usr/local/bin/age:ro \
  "$HISTOIRE_IMAGE" backup --config /config/config.toml \
  --output "/backups/$name" --recipient "$BACKUP_RECIPIENT" >/dev/null
  names+=("$name")
done
restart
trap - EXIT
for name in "${names[@]}"; do
  gcloud storage cp --quiet "backups/$name" "gs://$BACKUP_BUCKET/$name" >/dev/null 2>&1
done
# Rotate scheduled server copies only after successful off-disk upload; migration copies stay.
find backups -maxdepth 1 -type f -name 'scheduled-*.age' -mtime +2 -delete
touch backup-success
