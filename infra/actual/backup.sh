#!/usr/bin/env bash
# Weekly Actual Budget backup to Cloudflare R2.
# Pauses actual-server briefly for a consistent SQLite snapshot, archives
# /mnt/data/actual/, /mnt/data/college/ and the Hub's reconcile plan, uploads to R2,
# then prunes archives older than $KEEP weeks.
# Managed by the actual-backup systemd timer (see docs/install-actual.md §12).
set -euo pipefail

BUCKET="household-os-backups"
# Overridable so deploy.sh can keep pre-deploy snapshots apart from the weekly set
# (each prefix prunes on its own).
PREFIX="${BACKUP_PREFIX:-actual-backups}"
KEEP="${BACKUP_KEEP:-8}"
TIMESTAMP=$(date -u +%Y%m%dT%H%M%SZ)
ARCHIVE="/tmp/actual-${TIMESTAMP}.tar.gz"
COMPOSE_DIR="/opt/household-os/actual"

log() { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] $*"; }

log "Starting backup (timestamp=${TIMESTAMP})"

# Pause actual-server and college-app for a consistent snapshot (Docker pause is sub-second;
# Caddy and actual-mcp stay up and serve cached data during the pause).
docker compose -f "${COMPOSE_DIR}/docker-compose.yml" pause actual-server college-app
trap 'docker compose -f "${COMPOSE_DIR}/docker-compose.yml" unpause actual-server college-app 2>/dev/null || true' EXIT

# The Hub's reconcile plan is hand-written config, so it's backed up; hub.db is a cache
# rebuilt from Actual, so it isn't. The plan is optional, so add it only if present.
EXTRA=()
[ -f /mnt/data/hub/reconcile-plan.json ] && EXTRA+=(hub/reconcile-plan.json)

tar -czf "${ARCHIVE}" -C /mnt/data actual college "${EXTRA[@]}"
log "Archive created: $(du -sh "${ARCHIVE}" | cut -f1)"

docker compose -f "${COMPOSE_DIR}/docker-compose.yml" unpause actual-server college-app
trap - EXIT
log "actual-server and college-app resumed"


rclone copy --s3-no-check-bucket "${ARCHIVE}" "r2:${BUCKET}/${PREFIX}/"
log "Uploaded to r2:${BUCKET}/${PREFIX}/actual-${TIMESTAMP}.tar.gz"
rm -f "${ARCHIVE}"

# Prune oldest archives, keeping the last $KEEP.
# lsf prints bare names; archive names embed a UTC timestamp, so a name sort is a date
# sort. (`rclone ls` prefixes the size, which made `sort` order by size.)
COUNT=$(rclone lsf --s3-no-check-bucket "r2:${BUCKET}/${PREFIX}/" | wc -l)
DELETE=$(( COUNT - KEEP ))
if [ "${DELETE}" -gt 0 ]; then
  log "Pruning ${DELETE} old archive(s) (keeping ${KEEP})"
  rclone lsf --s3-no-check-bucket "r2:${BUCKET}/${PREFIX}/" \
    | sort \
    | head -n "${DELETE}" \
    | while IFS= read -r f; do
        rclone delete --s3-no-check-bucket "r2:${BUCKET}/${PREFIX}/${f}"
        log "Deleted: ${f}"
      done
fi

log "Backup complete."
