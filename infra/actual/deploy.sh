#!/usr/bin/env bash
# Roll a release out on the VPS. Run by .github/workflows/deploy.yml (ADR-0010) after it
# uploads infra/{actual,hub,college,landing} to /opt/household-os/releases/<sha>/, and
# safe to run by hand to redeploy that release:
#
#   /opt/household-os/releases/<sha>/actual/deploy.sh /opt/household-os/releases/<sha>
#
# Steps: preflight (refuses before touching anything) -> install files -> pull the
# auto-updated images -> pre-deploy backup -> build + up -> reload Caddy -> health check.
# If an auto-updated service's NEW image isn't healthy, it is put back on its previous
# image and the script exits non-zero (the workflow run goes red).
#
# Secrets never travel with a release: the *.env files and certs/ stay on the server.
# See docs/runbook-deploy.md.
set -euo pipefail

ROOT="/opt/household-os"
COMPOSE_DIR="${ROOT}/actual"
# Services whose image tag moves upstream (ADR-0009); pulled on every run.
AUTO_UPDATE=(actual-mcp)
HEALTH_TIMEOUT=240
KEEP_RELEASES=5
HOST_VARS=(BUDGET_HOST MCP_HOST COLLEGE_HOST ACTUAL_API_HOST LANDING_HOST)

log() { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] $*"; }
die() { log "ERROR: $*"; exit 1; }
compose() { docker compose --project-directory "${COMPOSE_DIR}" -f "${COMPOSE_DIR}/docker-compose.yml" "$@"; }

RELEASE="${1:-}"
[ -n "${RELEASE}" ] && [ -d "${RELEASE}/actual" ] || die "usage: $0 <release-dir>"
RELEASE="$(cd "${RELEASE}" && pwd)"

# One deploy at a time (a nightly run and a merge can overlap).
exec 9>/var/lock/household-os-deploy.lock
flock -w 600 9 || die "another deploy holds the lock"

log "Deploying release $(basename "${RELEASE}")"

# ── 1. Preflight: nothing below this block runs unless all of it passes ─────────────
[ -f "${COMPOSE_DIR}/.env" ] || die "${COMPOSE_DIR}/.env missing (copy .env.example; runbook-deploy.md §1)"
for v in "${HOST_VARS[@]}"; do
  val="$(grep -E "^${v}=" "${COMPOSE_DIR}/.env" | tail -n1 | cut -d= -f2- || true)"
  [ -n "${val}" ] || die "${v} is empty in ${COMPOSE_DIR}/.env"
  case "${val}" in *example.com) die "${v} is still a placeholder (${val})" ;; esac
done

# The new compose file must parse against the live env files...
docker compose --project-directory "${COMPOSE_DIR}" -f "${RELEASE}/actual/docker-compose.yml" \
  config -q || die "new docker-compose.yml does not validate"
# ...and the new Caddyfile must load with the real hostnames and certs.
if ! out="$(docker run --rm --env-file "${COMPOSE_DIR}/.env" \
    -v "${RELEASE}/actual/Caddyfile:/etc/caddy/Caddyfile:ro" \
    -v "${COMPOSE_DIR}/certs:/certs:ro" \
    caddy:2 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1)"; then
  echo "${out}" | tail -n 5
  die "new Caddyfile does not validate"
fi
log "Preflight passed"

# ── 2. Install files ───────────────────────────────────────────────────────────────
# cp writes over existing files in place, which keeps the inode of the bind-mounted
# Caddyfile (a replace-by-rename would leave Caddy reading the old file). Files that
# exist only on the server (.env, *.env, certs/) are untouched; files deleted from the
# repo are not deleted here.
for d in actual hub college landing; do
  mkdir -p "${ROOT}/${d}"
  cp -r "${RELEASE}/${d}/." "${ROOT}/${d}/"
done
log "Files installed"

# ── 3. Pull auto-updated images, remembering what is running now ──────────────────────
declare -A OLD_IMAGE
running_image() {
  local cid
  cid="$(compose ps -q "$1" 2>/dev/null || true)"
  [ -n "${cid}" ] && docker inspect -f '{{.Image}}' "${cid}" || true
}
for svc in "${AUTO_UPDATE[@]}"; do
  OLD_IMAGE[${svc}]="$(running_image "${svc}")"
  # Hold the current image under a local tag: once the pull moves the upstream tag,
  # Docker (containerd image store) would otherwise drop it and there'd be nothing
  # to roll back to.
  if [ -n "${OLD_IMAGE[${svc}]}" ]; then
    docker tag "${OLD_IMAGE[${svc}]}" "household-os-rollback/${svc}:previous" \
      || log "${svc}: WARNING can't hold the current image; no automatic rollback this run"
  fi
done
compose pull "${AUTO_UPDATE[@]}"

# ── 4. Pre-deploy backup (own R2 prefix so it never prunes the weekly set) ─────────────
BACKUP_PREFIX="actual-predeploy" BACKUP_KEEP=14 bash "${COMPOSE_DIR}/backup.sh"

# ── 5. Build and roll out ─────────────────────────────────────────────────────────────
compose build
compose up -d --remove-orphans
# Compose's own "has the image changed?" check misses a tag that moved back and forth
# (as after a rollback), so recreate explicitly when the tag no longer matches.
for svc in "${AUTO_UPDATE[@]}"; do
  ref="$(docker inspect -f '{{.Config.Image}}' "$(compose ps -q "${svc}")")"
  if [ "$(docker image inspect -f '{{.Id}}' "${ref}")" != "$(running_image "${svc}")" ]; then
    compose up -d --force-recreate "${svc}"
  fi
done
# Caddy doesn't notice a changed Caddyfile on its own; reload is graceful.
compose exec -T -w /etc/caddy caddy caddy reload --config /etc/caddy/Caddyfile

# ── 6. Health check, with rollback for auto-updated images ────────────────────────────
state() {
  local cid
  cid="$(compose ps -q "$1" 2>/dev/null || true)"
  [ -n "${cid}" ] || { echo missing; return; }
  docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${cid}"
}
wait_ok() {  # healthy, or running for a service without a healthcheck
  local svc="$1" deadline=$((SECONDS + HEALTH_TIMEOUT)) s
  while [ "${SECONDS}" -lt "${deadline}" ]; do
    s="$(state "${svc}")"
    case "${s}" in healthy|running) return 0 ;; esac
    sleep 5
  done
  log "${svc}: not healthy after ${HEALTH_TIMEOUT}s (state: $(state "${svc}"))"
  return 1
}

failed=0
for svc in $(compose config --services); do
  if wait_ok "${svc}"; then
    log "${svc}: ok"
    continue
  fi
  failed=1
  compose logs --tail=40 "${svc}" || true
  for auto in "${AUTO_UPDATE[@]}"; do
    [ "${svc}" = "${auto}" ] || continue
    old="${OLD_IMAGE[${svc}]:-}"
    new="$(running_image "${svc}")"
    if [ -n "${old}" ] && [ "${old}" != "${new}" ]; then
      ref="$(docker inspect -f '{{.Config.Image}}' "$(compose ps -q "${svc}")")"
      log "${svc}: rolling back ${ref} to previous image ${old}"
      if ! docker tag "household-os-rollback/${svc}:previous" "${ref}" || ! compose up -d --force-recreate "${svc}"; then
        log "${svc}: ROLLBACK FAILED; pin the previous digest by hand (runbook-deploy.md §4)"
      elif wait_ok "${svc}"; then
        log "${svc}: rolled back and healthy"
      else
        log "${svc}: STILL unhealthy after rollback"
      fi
    fi
  done
done
[ "${failed}" -eq 0 ] || die "deploy finished with unhealthy services (see above)"

# ── 7. Record and tidy ───────────────────────────────────────────────────────────────
basename "${RELEASE}" > "${ROOT}/.deployed-release"
for svc in "${AUTO_UPDATE[@]}"; do
  log "${svc} image: $(docker inspect -f '{{index .RepoDigests 0}}' "$(running_image "${svc}")" 2>/dev/null || echo unknown)"
done
docker image prune -f >/dev/null   # dangling layers only: previous :latest pulls, old builds
# Keep the newest few releases (the one just deployed is always among them).
# Release dirs are named by commit SHA, so plain ls is safe here.
# shellcheck disable=SC2012
ls -1dt "${ROOT}/releases"/*/ 2>/dev/null | tail -n +$((KEEP_RELEASES + 1)) | xargs -r rm -rf
log "Deploy complete"
