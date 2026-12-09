# Runbook: Hub backend deployment & updates

**Stack:** Python/FastAPI app at `/opt/household-os/hub` (built as the `hub` container in `/opt/household-os/actual/docker-compose.yml`)
**Served at:** `https://example.com/api/*` — the apex, routed by Caddy, behind the apex's Cloudflare Access app
**Data:** `/mnt/data/hub/hub.db` (SQLite) — a cache of Actual plus worker heartbeats; safe to delete, rebuilt on the next worker run
**Depends on:** the `actual-http-api` sidecar ([`install-actual-http-api.md`](install-actual-http-api.md))
**Verify:** load `https://example.com/api/health` in a signed-in browser, or from the VPS see §3 (the container has no host port)

Why Python and why this shape: [ADR-0008](decisions/0008-hub-backend-python.md).

```
browser ──▶ Cloudflare Access ──▶ Caddy (apex)
                                   ├─ /api/*  ──▶ hub:8000 ──GET──▶ actual-http-api:5007 ──▶ actual-server:5006
                                   └─ else    ──▶ /srv/landing (static page)
```

**Endpoints**

| Path | What |
|---|---|
| `GET /api/health` | Per-worker heartbeat: `last_success_at`, `last_error`, `stale` (no success in 2 intervals). `status` is `ok` or `degraded`. |
| `GET /api/budget/kpis` | Latest budget KPI snapshot + the finance worker's heartbeat. `503` until the first successful run. |
| `GET /api/docs` | Swagger UI. |

---

## 1 — Initial deployment

**Prerequisite:** the landing page is deployed (`runbook-landing-updates.md`) and
`actual-http-api` is up (`install-actual-http-api.md`). No Terraform changes — the Hub reuses
the apex's DNS record, certificate and Access app.

### 1a. Copy files to the VPS

**bash (macOS/Linux):**
```bash
IP=$(cd infra/terraform && terraform output -raw server_ipv4)
ssh root@$IP "mkdir -p /opt/household-os/hub"
scp -r infra/hub/* root@$IP:/opt/household-os/hub/
# The landing page carries the Money-card KPI tiles that call /api — copy it too.
scp -r infra/landing/* root@$IP:/opt/household-os/landing/
scp infra/actual/docker-compose.yml infra/actual/Caddyfile infra/actual/hub.env.example root@$IP:/opt/household-os/actual/
```

**PowerShell 7 (Windows):**
```powershell
$IP = terraform -chdir=infra/terraform output -raw server_ipv4
ssh root@$IP "mkdir -p /opt/household-os/hub"
scp -r infra\hub\* root@${IP}:/opt/household-os/hub/
# The landing page carries the Money-card KPI tiles that call /api — copy it too.
scp -r infra\landing\* root@${IP}:/opt/household-os/landing/
scp infra\actual\docker-compose.yml root@${IP}:/opt/household-os/actual/docker-compose.yml
scp infra\actual\Caddyfile root@${IP}:/opt/household-os/actual/Caddyfile
scp infra\actual\hub.env.example root@${IP}:/opt/household-os/actual/hub.env.example
```

> **The Caddyfile reads its hostnames from `/opt/household-os/actual/.env`.** If that file
> doesn't exist yet, create it before reloading Caddy (`runbook-deploy.md` §1a). Otherwise
> Caddy falls back to the `example.com` placeholders.

### 1b. Create the env file

```bash
ssh root@$IP
cd /opt/household-os/actual
cp hub.env.example hub.env
chmod 600 hub.env
nano hub.env
```

```
ACTUAL_API_KEY=<same value as API_KEY in actual-http-api.env>
ACTUAL_BUDGET_SYNC_ID=<your Sync ID — same as in actual-http-api.env>
ACTUAL_BUDGET_ENCRYPTION_PASSWORD=<only if E2E encryption is on, else blank>
```

Optionally set per-account reconcile cadences now (§5); without a plan every account is
expected monthly.

If you skip this step the Hub still starts; the finance worker is disabled and
`/api/health` reports `"finance": {"configured": false}`.

### 1c. Build and start

```bash
mkdir -p /mnt/data/hub
cd /opt/household-os/actual
docker compose build hub
docker compose up -d hub
# Caddy does NOT re-read a changed Caddyfile on its own, and `up -d caddy` won't recreate
# it when its service definition is unchanged — reload explicitly to pick up /api:
docker compose exec -w /etc/caddy caddy caddy reload
docker compose ps hub
docker compose logs --tail=20 hub
# Expect: "Application startup complete." then "hub.worker finance ok"
```

Check the route end-to-end through Caddy (from the VPS, bypassing Cloudflare):
```bash
curl -sk --resolve example.com:443:127.0.0.1 https://example.com/api/health
# Expect JSON with "finance": {... "last_error": null ...}. An empty 404 means Caddy is
# still on the old config — re-run the reload above.
```

Reload `https://example.com`: the Money card shows the four figures and "Updated N min ago".

---

## 2 — Applying updates

> **With continuous deployment set up ([`runbook-deploy.md`](runbook-deploy.md)), merging to
> `main` does this for you.** The manual steps below are the fallback when the pipeline isn't
> available.

**bash (macOS/Linux):**
```bash
IP=$(cd infra/terraform && terraform output -raw server_ipv4)
scp -r infra/hub/* root@$IP:/opt/household-os/hub/
ssh root@$IP "cd /opt/household-os/actual && docker compose build hub && docker compose up -d hub"
```

**PowerShell 7 (Windows):**
```powershell
$IP = terraform -chdir=infra/terraform output -raw server_ipv4
scp -r infra\hub\* root@${IP}:/opt/household-os/hub/
ssh root@$IP "cd /opt/household-os/actual && docker compose build hub && docker compose up -d hub"
```

Schema changes are `CREATE TABLE IF NOT EXISTS` today. Because the database is a rebuildable
cache, the escape hatch for a bad schema is: stop the hub, delete `/mnt/data/hub/hub.db*`,
start it again.

---

## 3 — Verify, troubleshoot, rollback

### Verify (on the VPS)
```bash
cd /opt/household-os/actual
docker compose exec hub python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/api/health').read().decode())"
```
Unauthenticated from outside, `curl -sI https://example.com/api/health` should 302 to the
Google login (Cloudflare Access), not return JSON.

### Card footer states

| Footer | Meaning | Look at |
|---|---|---|
| Updated N min ago | Healthy. | — |
| Stale — updated N h ago | Finance worker has not succeeded for 2+ intervals; the page shows the last good snapshot. | `docker compose logs hub` and `/api/health` → `last_error` (usually wrong key/Sync ID, or `actual-http-api` down) |
| `/api/health` `last_error` starts `404 from GET /accounts:` | actual-http-api couldn't load the budget — almost always the Sync ID. The message after the colon is actual-http-api's own reason. | Compare `ACTUAL_BUDGET_SYNC_ID` in `hub.env` with Actual → Settings → Advanced → **Sync ID** (not the budget file ID/name), then `docker compose up -d hub` |
| `last_error` starts `500 from GET /accounts: Unknown error` | `actual-http-api` can't read the budget — most often its image is older than `actual-server`. | `docker compose logs actual-http-api`; keep its tag in step with Actual (`install-actual-http-api.md` → Version pinning) |
| Budget figures unavailable | No snapshot yet (first run pending, `hub.env` missing) or the hub is down. | `docker compose ps hub`, `/api/health` |

### Rollback
1. Revert the git commit locally.
2. Re-run §2. The database needs no restore (it's a cache). To remove the Hub entirely,
   also remove the `hub` service and the `handle /api/*` block, re-copy
   `docker-compose.yml`/`Caddyfile`, and `docker compose up -d --remove-orphans`.

### Backups
`hub.db` is not included in `backup.sh` on purpose: it holds only data derived from Actual.
When the Hub gains data it owns, add Litestream (design §5.1) in the same change. The one
hand-written file, `reconcile-plan.json` (§5), *is* in the weekly backup.

---

## 4 — Local development

**bash (macOS/Linux):**
```bash
cd infra/hub
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
# Run against a real/forwarded actual-http-api:
ACTUAL_API_URL=http://localhost:5007/v1 ACTUAL_API_KEY=... ACTUAL_BUDGET_SYNC_ID=... \
  uvicorn hub.main:create_app --factory --reload
```

**PowerShell 7 (Windows):**
```powershell
cd infra\hub
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
$env:ACTUAL_API_URL="http://localhost:5007/v1"; $env:ACTUAL_API_KEY="..."; $env:ACTUAL_BUDGET_SYNC_ID="..."
uvicorn hub.main:create_app --factory --reload
```

### KPI definitions

| Figure | Definition |
|---|---|
| Uncategorized | Transactions in on-budget accounts with no category, excluding transfers between two on-budget accounts (matches Actual's "uncategorized" view; split parents are judged by their children). |
| Overspent | Visible expense categories with a negative balance in the current month (UTC). |
| Unreconciled | Transactions not yet reconciled (cleared or not) in open on-budget accounts. Hover for the per-account breakdown. |
| Reconcile due | Open on-budget accounts past their reconcile cadence (§5) that have unreconciled transactions. "Last reconciled" is the newest reconciled transaction's date — a proxy for Actual's `last_reconciled`, which the API doesn't expose, so it reads a few days earlier than the day you actually reconciled. Hover for every account's status. |

---

## 5 — Reconcile plan

Not every account needs reconciling monthly. `/mnt/data/hub/reconcile-plan.json` says how
often each one is expected to, in days; the "Reconcile due" tile counts accounts past theirs.

```json
{
  "default_days": 31,
  "accounts": {
    "Savings": 90,
    "HSA": 365,
    "Cash": null
  }
}
```

- Keys are account names exactly as Actual shows them (emoji included). A name that matches no
  account is logged as a warning (`docker compose logs hub`) and otherwise ignored.
- Unlisted accounts get `default_days`. `null` means "don't track" (it still counts toward
  Unreconciled).
- No file means every account is on 31 days. A malformed file fails the finance worker run,
  so `/api/health` shows the error in `last_error` and the card goes stale until it's fixed.
- The worker re-reads the file every run, so you don't need a restart. Changes show within 15 min.
- The file lives on the data volume so Hub updates don't overwrite it. `backup.sh` includes
  it in the weekly archive; `restore.sh` restores it, copying the current one aside as
  `reconcile-plan.json.bak.<timestamp>` first. To pick up this change, re-copy both scripts
  (`docs/install-actual.md` Part 12).

Create it from the example (copied with the Hub code in §1a/§2):

**bash (macOS/Linux):**
```bash
ssh root@$IP "cp -n /opt/household-os/hub/reconcile-plan.example.json /mnt/data/hub/reconcile-plan.json"
ssh -t root@$IP "nano /mnt/data/hub/reconcile-plan.json"
```

**PowerShell 7 (Windows):**
```powershell
ssh root@$IP "cp -n /opt/household-os/hub/reconcile-plan.example.json /mnt/data/hub/reconcile-plan.json"
ssh -t root@$IP "nano /mnt/data/hub/reconcile-plan.json"
```

Validate after editing:
```bash
ssh root@$IP "python3 -m json.tool /mnt/data/hub/reconcile-plan.json > /dev/null && echo ok"
```

This update also changes `docker-compose.yml` (the `RECONCILE_PLAN_PATH` variable). When you
apply it, copy the compose file too and recreate the container:
`scp infra/actual/docker-compose.yml root@$IP:/opt/household-os/actual/`, then
`docker compose up -d hub`.
