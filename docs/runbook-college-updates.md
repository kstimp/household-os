# Runbook: college fund calculator deployment & updates

**Stack:** Node.js app at `/opt/household-os/college` (built as `college-app` container in `/opt/household-os/actual/docker-compose.yml`)  
**Data:** `/mnt/data/college` (persistent volume containing the SQLite database `data.db`)  
**Backups:** Pauses and backups via `infra/actual/backup.sh` → Cloudflare R2 (weekly/manual)  
**Verify:** `docker compose ps` shows `actual-college-app-1` as `running`  

---

## 1 — Initial deployment checklist

Follow these steps for the first-time setup of the subdomain, certificates, application, and routing.

### 1a. Apply Terraform changes (locally)
Run Terraform from your local machine to create the DNS records, Cloudflare Zero Trust Access configurations, and generated Origin TLS certificates:

**bash (macOS/Linux):**
```bash
cd infra/terraform
# apply: in HCP, not the CLI. Merge the change and confirm the run, or start a
# run for a variable-only change (docs/runbook-terraform.md §2 / §3)
terraform output -raw college_origin_cert_pem > college-origin.pem
terraform output -raw college_origin_key_pem > college-origin.key
```

**PowerShell 7 (Windows):**
```powershell
cd infra/terraform
# apply: in HCP, not the CLI. Merge the change and confirm the run, or start a
# run for a variable-only change (docs/runbook-terraform.md §2 / §3)
terraform output -raw college_origin_cert_pem > $env:TEMP\college-origin.pem
terraform output -raw college_origin_key_pem  > $env:TEMP\college-origin.key
```

### 1b. Prepare VPS directories and copy files
On your local machine, run the following to copy the application code, docker compose configs, and backup scripts to the VPS:

**bash (macOS/Linux):**
```bash
# Define your server IP
IP=$(cd infra/terraform && terraform output -raw server_ipv4)

# Create folders on the VPS
ssh root@$IP "mkdir -p /opt/household-os/college /opt/household-os/actual/certs"

# Copy SSL certificates
scp college-origin.pem root@$IP:/opt/household-os/actual/certs/college-origin.pem
scp college-origin.key root@$IP:/opt/household-os/actual/certs/college-origin.key
ssh root@$IP "chmod 600 /opt/household-os/actual/certs/college-origin.key"

# Clean up local temporary certificate files
rm college-origin.pem college-origin.key

# Sync application source code
scp -r infra/college/* root@$IP:/opt/household-os/college/

# Sync updated deployment configs
scp infra/actual/docker-compose.yml infra/actual/Caddyfile infra/actual/backup.sh infra/actual/restore.sh root@$IP:/opt/household-os/actual/
```

**PowerShell 7 (Windows):**
```powershell
# Define your server IP
$IP = terraform -chdir=infra/terraform output -raw server_ipv4

# Create folders on the VPS
ssh root@$IP "mkdir -p /opt/household-os/college /opt/household-os/actual/certs"

# Copy SSL certificates (braces around IP are required to prevent drive conflicts)
scp $env:TEMP\college-origin.pem root@${IP}:/opt/household-os/actual/certs/college-origin.pem
scp $env:TEMP\college-origin.key root@${IP}:/opt/household-os/actual/certs/college-origin.key
ssh root@$IP "chmod 600 /opt/household-os/actual/certs/college-origin.key"

# Clean up local temporary certificate files
Remove-Item $env:TEMP\college-origin.pem, $env:TEMP\college-origin.key

# Sync application source code (uses backslashes locally)
scp -r infra\college\* root@${IP}:/opt/household-os/college/

# Sync updated deployment configs
scp infra\actual\docker-compose.yml root@${IP}:/opt/household-os/actual/docker-compose.yml
scp infra\actual\Caddyfile root@${IP}:/opt/household-os/actual/Caddyfile
scp infra\actual\backup.sh root@${IP}:/opt/household-os/actual/backup.sh
scp infra\actual\restore.sh root@${IP}:/opt/household-os/actual/restore.sh
```

### 1c. Set the college host and launch
SSH into the VPS, set the college host in `.env`, build, and launch:
```bash
ssh root@$IP

# Set the college host for the Caddyfile (read from .env; see .env.example)
sed -i '/^COLLEGE_HOST=/d' /opt/household-os/actual/.env 2>/dev/null
echo COLLEGE_HOST=college.example.com >> /opt/household-os/actual/.env

# Build and start the college fund application
cd /opt/household-os/actual
docker compose build college-app
docker compose up -d

# Check Caddy logs to verify TLS binding and routing
docker compose logs caddy
```

---

## 2 — Applying updates (subsequent releases)

> **With continuous deployment set up ([`runbook-deploy.md`](runbook-deploy.md)), merging to
> `main` does this for you.** The manual steps below are the fallback when the pipeline isn't
> available.

When you make changes to the frontend (`public/`) or backend (`src/`) code and want to deploy them:

**bash (macOS/Linux):**
```bash
IP=$(cd infra/terraform && terraform output -raw server_ipv4)

# 1. Sync updated files to the VPS (overwriting old files)
scp -r infra/college/* root@$IP:/opt/household-os/college/
scp infra/actual/docker-compose.yml root@$IP:/opt/household-os/actual/

# 2. SSH into VPS, rebuild and restart
ssh root@$IP
cd /opt/household-os/actual
docker compose build college-app
docker compose up -d college-app
docker compose ps college-app
docker compose logs college-app
```

**PowerShell 7 (Windows):**
```powershell
$IP = terraform -chdir=infra/terraform output -raw server_ipv4

# 1. Sync updated files to the VPS (overwriting old files)
scp -r infra\college\* root@${IP}:/opt/household-os/college/
scp infra\actual\docker-compose.yml root@${IP}:/opt/household-os/actual/docker-compose.yml

# 2. SSH into VPS, rebuild and restart
ssh root@$IP
# (On the VPS remote shell):
# cd /opt/household-os/actual
# docker compose build college-app
# docker compose up -d college-app
# docker compose ps college-app
# docker compose logs college-app
```

---

## 3 — Rollback & restores

### Data Rollbacks
The SQLite database `/mnt/data/college/data.db` is backed up weekly (and can be backed up manually via `/opt/household-os/actual/backup.sh`) in the unified `household-os-backups` R2 bucket.

To restore both Actual Budget and the College Fund app databases to a previous snapshot, follow the instructions in [`runbook-backups.md`](runbook-backups.md) and run:
```bash
ssh root@$IP
/opt/household-os/actual/restore.sh
```
This script will:
1. Stop `actual-server`, `actual-mcp`, and `college-app`.
2. Move `/mnt/data/actual` and `/mnt/data/college` aside to backups.
3. Extract the chosen unified tar archive.
4. Restart all services.

### Code Rollbacks
To roll back a bad code release:
1. Revert your git commit locally.
2. Follow **§2 — Applying updates** using the reverted codebase.

---

## 4 — Node version and dependencies

The app runs on the **Node.js LTS** line set in `infra/college/Dockerfile` (both `FROM` lines),
and CI installs the same major (`node-version` in `.github/workflows/ci.yml`). Keep the two
in step. Currently Node 24, supported until April 2028. Move to the next LTS before then:
<https://nodejs.org/en/about/previous-releases>.

Dependencies are pinned by `infra/college/package-lock.json`. When GitHub shows Dependabot
alerts for `infra/college`, or when bumping Node:

**bash (macOS/Linux):**
```bash
cd infra/college
npm audit            # what's affected
npm update           # newest versions within the ranges in package.json
npm audit            # should now say: found 0 vulnerabilities
npm start            # then exercise the calculator at http://localhost:3000 (DB_PATH=./data.db)
```

**PowerShell 7 (Windows):**
```powershell
cd infra\college
npm audit
npm update
npm audit
$env:DB_PATH = ".\data.db"; npm start
```

If `npm audit` still lists something, the fix needs a new major version: raise that range in
`package.json` with `npm install <pkg>@^<major>` and retest. `better-sqlite3` is a native
module: a major bump can drop Node versions (13.x needs Node 22+), so check its `engines`
with `npm view better-sqlite3 engines` before changing Node. Open a PR. Merging it deploys the
rebuilt container (`runbook-deploy.md`).
