# Installing the Actual HTTP REST API Sidecar

This walks you through deploying [`jhonderson/actual-http-api`](https://github.com/jhonderson/actual-http-api)
alongside the existing Actual Budget stack. The sidecar wraps `@actual-app/api` in a plain
REST interface with Swagger docs, so the Hub backend (Python/FastAPI) and any other REST
client can query budget data without embedding the Node library in-process.

**Prerequisites:** Complete `docs/install-actual.md` first. The sidecar depends on a running
`actual-server` container and the same Hetzner VPS + Cloudflare account.

**What you'll end up with:** A REST API at `https://actual-api.yourdomain.com` gated by
a static API key, covering accounts, transactions,
budget months, categories, payees, schedules, and rules — full CRUD.

**Architecture:**
```
REST client / Hub backend
        │
        ▼
Cloudflare (TLS + rate limit + WAF rule, no Access app)
        │
        ▼
Caddy (origin TLS termination)
        │
        ▼
actual-http-api:5007   ──── internal Docker network ────▶  actual-server:5006
  /mnt/data/actual-http-api   (own synced budget copy)
```

**Security model:** There is deliberately no Cloudflare Access application on this host.
Programmatic REST clients can't perform interactive browser SSO. The gate is the `API_KEY`
you set in `actual-http-api.env`. Cloudflare still provides TLS and two edge rules in
front of it, managed in Terraform (issue #35), the same as for the MCP server (ADR-0002):

- **Rate limit:** an IP that sends more than `edge_rate_limit_requests_per_10s` (default 50)
  requests in 10 s to `/v1/*` is blocked for 10 s. The Hub calls this API over the internal
  Docker network, so it never counts against the limit.
- **Custom WAF rule:** the Swagger UI (`/api-docs*`) is blocked at the edge (403). It needs
  no key and would map the whole API for anyone who finds the host. To read it, use the
  on-server check in Part 6.
  The same rule blocks `GET /v1/budgets` (exact path) and `/v1/actualhttpapiversion`
  (issue #48). `actual-http-api` serves both **without checking the key**, an upstream bug:
  the first lists every budget's name and Sync ID, the second the sidecar version. Every
  `/v1/budgets/<sync-id>/…` route still enforces the key and stays reachable. External
  clients lose only the budget list; they already have the Sync ID they're configured with.
  Once an upstream release fixes the bug and we've upgraded to it, decide in issue #48
  whether to keep this block as defense in depth.

---

## Part 1 — Provision the new Cloudflare resources

### 1a. Apply the Terraform change

The new resources (DNS record, origin cert) are already defined in `infra/terraform/main.tf`.
From `infra/terraform/`:

```bash
terraform plan
# Expect 4 new resources:
#   cloudflare_record.actual_api
#   tls_private_key.actual_api_origin
#   tls_cert_request.actual_api_origin
#   cloudflare_origin_ca_certificate.actual_api

# apply: in HCP, not the CLI. Merge the change and confirm the run, or start a

# run for a variable-only change (docs/runbook-terraform.md §2 / §3)
```

### 1b. Capture the new origin certificate

**bash (macOS/Linux):**
```bash
terraform output -raw actual_api_origin_cert_pem > /tmp/actual-api-origin.pem
terraform output -raw actual_api_origin_key_pem  > /tmp/actual-api-origin.key
```

**PowerShell 7 (Windows):**
```powershell
terraform output -raw actual_api_origin_cert_pem > $env:TEMP\actual-api-origin.pem
terraform output -raw actual_api_origin_key_pem  > $env:TEMP\actual-api-origin.key
```

Note the API hostname for the steps below:

```bash
terraform output actual_api_host
# e.g. actual-api.yourdomain.com
```

---

## Part 2 — Configure secrets on the server

Set `$IP` if it isn't already (same as install-actual.md Part 6/7):

**bash:**
```bash
IP=$(terraform output -raw server_ipv4)
```

**PowerShell:**
```powershell
$IP = terraform output -raw server_ipv4
```

### 2a. Generate an API key

```bash
openssl rand -hex 32
# e.g. a3f8c21d9b4e7f60a1c5d8e2b9f3a6c4d7e1b8f5a2c9d6e3b0f7a4c1d8e5b2f9
```

Copy this value — you'll need it in the env file and whenever you call the API.

### 2b. Create the env file on the server

SSH into the server and create `actual-http-api.env` from the example:

```bash
ssh root@$IP
cd /opt/household-os/actual
cp actual-http-api.env.example actual-http-api.env
```

Fill in the values (the file is pre-commented with where each value comes from):

```bash
nano actual-http-api.env
```

```
API_KEY=<output from Step 2a>
ACTUAL_SERVER_PASSWORD=<your Actual server password from install-actual.md §10a>
ACTUAL_BUDGET_SYNC_ID=<your Sync ID from install-actual.md §10e>
ACTUAL_BUDGET_ENCRYPTION_PASSWORD=<your E2E password if enabled, else leave blank>
```

Save and exit (`Ctrl+O`, `Enter`, `Ctrl+X` in nano).

Exit the SSH session:
```bash
exit
```

---

## Part 3 — Copy the origin certificate to the server

**bash:**
```bash
scp /tmp/actual-api-origin.pem root@$IP:/opt/household-os/actual/certs/actual-api-origin.pem
scp /tmp/actual-api-origin.key root@$IP:/opt/household-os/actual/certs/actual-api-origin.key
ssh root@$IP 'chmod 600 /opt/household-os/actual/certs/actual-api-origin.key'
```

**PowerShell:**
```powershell
scp $env:TEMP\actual-api-origin.pem root@${IP}:/opt/household-os/actual/certs/actual-api-origin.pem
scp $env:TEMP\actual-api-origin.key root@${IP}:/opt/household-os/actual/certs/actual-api-origin.key
ssh root@$IP 'chmod 600 /opt/household-os/actual/certs/actual-api-origin.key'
```

---

## Part 4 — Update the Caddyfile

The Caddyfile reads this site's address from `ACTUAL_API_HOST` in
`/opt/household-os/actual/.env`. Set it:

**bash:**
```bash
ACTUAL_API_HOST=$(terraform output -raw actual_api_host)
ssh root@$IP "sed -i '/^ACTUAL_API_HOST=/d' /opt/household-os/actual/.env 2>/dev/null; echo ACTUAL_API_HOST=$ACTUAL_API_HOST >> /opt/household-os/actual/.env"
```

**PowerShell:**
```powershell
$actualApiHost = terraform output -raw actual_api_host
ssh root@$IP "sed -i '/^ACTUAL_API_HOST=/d' /opt/household-os/actual/.env 2>/dev/null; echo ACTUAL_API_HOST=$actualApiHost >> /opt/household-os/actual/.env"
```

Verify the Caddyfile looks right:
```bash
ssh root@$IP 'cat /opt/household-os/actual/Caddyfile'
# Should show actual-api.yourdomain.com in the new site block
```

---

## Part 5 — Deploy the sidecar

SSH in and pull the new image, then restart the stack to pick up the new service and the
updated Caddyfile:

```bash
ssh root@$IP
cd /opt/household-os/actual

# Pull the pinned image (26.12.1 — matches the version in docker-compose.yml)
docker compose pull actual-http-api

# Restart everything: Caddy picks up the new Caddyfile block,
# actual-http-api starts and syncs its own budget copy.
docker compose up -d

# Check all four services are Up:
docker compose ps
# Expected:
#   actual-server     Up (healthy)
#   actual-mcp        Up
#   actual-http-api   Up
#   caddy             Up
```

Watch the startup logs briefly:

```bash
docker compose logs --tail=30 actual-http-api
# Should show it connecting to actual-server:5006 and syncing the budget.
# Final line should be something like: "Server listening on port 5007"

docker compose logs --tail=20 caddy
# Should show a new TLS entry for actual-api.yourdomain.com — no errors.
```

Exit:
```bash
exit
```

---

## Part 6 — Verify

From your local machine (replace the placeholders with your real values):

```bash
API_HOST=$(terraform output -raw actual_api_host)
API_KEY=<your key from Step 2a>
SYNC_ID=<your Actual Sync ID>

# Health check — should return 200
curl -sf -H "X-Api-Key: $API_KEY" \
  "https://$API_HOST/v1/budgets/$SYNC_ID/months" | head -c 200
```

You should see a JSON array of budget month strings (e.g. `["2025-01","2025-02",...]`).

**Check that the Swagger docs are blocked at the edge:**

```bash
curl -s -o /dev/null -w "%{http_code}\n" "https://$API_HOST/api-docs/"
# Should print: 403  (Cloudflare's custom WAF rule)
```

PowerShell:

```powershell
(Invoke-WebRequest -Uri "https://$API_HOST/api-docs/" -SkipHttpErrorCheck).StatusCode
# Should print: 403
```

To read the API spec, fetch it on the server, through Caddy, which skips Cloudflare
(replace the host with your `actual_api_host`):

```bash
ssh root@$IP
curl -sk --resolve actual-api.yourdomain.com:443:127.0.0.1 \
  https://actual-api.yourdomain.com/api-docs/swagger.json | head -c 300
```

**Check that the keyless routes are blocked at the edge (issue #48):**

```bash
curl -s -o /dev/null -w "%{http_code}\n" "https://$API_HOST/v1/budgets"
curl -s -o /dev/null -w "%{http_code}\n" "https://$API_HOST/v1/actualhttpapiversion"
# Each should print: 403  (Cloudflare's custom WAF rule)
```

PowerShell:

```powershell
(Invoke-WebRequest -Uri "https://$API_HOST/v1/budgets" -SkipHttpErrorCheck).StatusCode
(Invoke-WebRequest -Uri "https://$API_HOST/v1/actualhttpapiversion" -SkipHttpErrorCheck).StatusCode
# Each should print: 403
```

**Test that requests without the key are rejected:**

```bash
curl -s "https://$API_HOST/v1/budgets/$SYNC_ID/months"
# Should print: {"error":"Forbidden"}  (HTTP 403 from actual-http-api itself)
```

PowerShell:

```powershell
$r = Invoke-WebRequest -Uri "https://$API_HOST/v1/budgets/$SYNC_ID/months" -SkipHttpErrorCheck
$r.StatusCode; $r.Content
# Should print: 403 and {"error":"Forbidden"}
```

The body tells the two 403s apart: the sidecar returns `{"error":"Forbidden"}`, while
Cloudflare's WAF block returns an HTML error page.

---

## Version pinning and upgrades

The `docker-compose.yml` pins `actual-http-api` to a specific version tag (`26.12.1`). Don't go below 26.12.1: earlier versions served `GET /v1/budgets` and `GET /v1/actualhttpapiversion` without the API key.
The version number tracks Actual Budget's release — keep it in sync with `actual-server`:

```bash
# Check what actual-server is currently running:
ssh root@$IP "docker inspect actualbudget/actual-server:latest | grep -i 'org.opencontainers.image.version'"

# To upgrade actual-http-api, update the tag in docker-compose.yml and redeploy:
# 1. Edit infra/actual/docker-compose.yml: change the tag to the new version
# 2. scp the updated file to the server
# 3. docker compose pull actual-http-api && docker compose up -d actual-http-api
```

Check the [actual-http-api releases](https://github.com/jhonderson/actual-http-api/releases)
page before upgrading — the changelog notes any breaking API changes.

---

## Rotating the API key

If the key is ever compromised:

```bash
# Generate a new key:
openssl rand -hex 32

# Update the env file on the server:
ssh root@$IP
nano /opt/household-os/actual/actual-http-api.env
# Replace API_KEY= with the new value, save

# Restart the container to pick up the new key:
docker compose -f /opt/household-os/actual/docker-compose.yml restart actual-http-api
exit

# Update any clients that use the old key (Hub backend env, etc.)
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `403 {"error":"Forbidden"}` on all requests | Missing or wrong API key | Check `X-Api-Key` header matches `API_KEY` in `actual-http-api.env`; restart the container after changing the env file |
| `502 Bad Gateway` from Caddy | `actual-http-api` container not running or still starting | `docker compose logs actual-http-api`; check it connected to `actual-server:5006` |
| Cloudflare 526 / cert error | Origin cert not in place or wrong hostname | Confirm `certs/actual-api-origin.pem` exists on the server and the Caddyfile hostname matches `terraform output actual_api_host` |
| Container starts but budget data is empty | First sync still running | Wait 30–60 seconds and retry — `@actual-app/api` downloads a full budget copy on first run |
| `ECONNREFUSED http://actual-server:5006` | `actual-server` not running, or `actual-http-api` started before it | `docker compose up -d actual-server` first; `depends_on` in `docker-compose.yml` should prevent this but `restart: unless-stopped` handles race conditions |
| Swagger UI at `/api-docs/` returns 403 from the internet | Expected: Cloudflare's custom WAF rule blocks it (issue #35) | Read it on the server instead (Part 6) |
| `GET /v1/budgets` or `/v1/actualhttpapiversion` returns 403 (HTML page) even with the key | Expected: the WAF rule blocks them because the sidecar doesn't check the key there (issue #48) | Configure clients with the Sync ID directly; on the server, query through Caddy as in Part 6 |
| Swagger at `/api-docs/swagger.json` returns 404 on the server | Older image version | Confirm image is `26.6.1` or later: `docker compose images actual-http-api` |
| `429`/Cloudflare error 1015 on API calls | Your client went over the edge rate limit (`edge_rate_limit_requests_per_10s` per 10 s) | Slow the client down, or raise the variable in HCP and apply (`runbook-terraform.md` §3) |
| Every budget request returns `500 "Unknown error while interacting with Actual Api"` | `actual-http-api` is older than `actual-server`: its bundled `@actual-app/api` can't open a budget written by a newer Actual | Bump the image tag to match the server's version (`docker compose exec actual-server node -e "console.log(require('./package.json').version)"` or Settings → About in Actual), then `docker compose pull actual-http-api && docker compose up -d actual-http-api` |
| Experimental endpoints return `501 Not Implemented` | `EXPERIMENTAL_OPERATIONS_ENABLED=false` (intentional) | This is expected. If you need these endpoints, set `EXPERIMENTAL_OPERATIONS_ENABLED=true` in `actual-http-api.env` and restart — understand the risk first (they use Actual internals that may change without notice) |
| Budget data is stale after a transaction | Sync runs on each API call | If data looks stale, check `docker compose logs actual-http-api` for sync errors; the most common cause is a wrong `ACTUAL_BUDGET_SYNC_ID` |
