# Installing the Actual HTTP REST API Sidecar

This walks you through deploying [`jhonderson/actual-http-api`](https://github.com/jhonderson/actual-http-api)
alongside the existing Actual Budget stack. The sidecar wraps `@actual-app/api` in a plain
REST interface with Swagger docs, so the Hub backend (Python/FastAPI) and your own scripts
can query budget data without embedding the Node library in-process.

**Prerequisites:** Complete `docs/install-actual.md` first. The sidecar depends on a running
`actual-server` container on the same Hetzner VPS. Reaching it from your own machine also
needs the server on your tailnet (`docs/install-tailscale.md`).

**What you'll end up with:** a REST API covering accounts, transactions, budget months,
categories, payees, schedules, and rules (full CRUD), gated by a static API key and
reachable only from inside the server and over your tailnet. It is **not** on the public
internet ([ADR-0012](decisions/0012-actual-api-tailnet-only.md)).

**Architecture:**
```
Hub backend ──── compose network ────┐
                                     ▼
Your machine ── tailnet (WireGuard) ── tailscale serve :8443 ── 127.0.0.1:5007
                                     │
                                     ▼
                              actual-http-api:5007 ── compose network ──▶ actual-server:5006
                                /mnt/data/actual-http-api   (own synced budget copy)
```

**Security model:** there is no public hostname, no Caddy site block and no Cloudflare record
for this API. Two layers gate it:

- **Network:** the container's port is published on the host's **loopback only**
  (`127.0.0.1:5007` in `docker-compose.yml`), so nothing outside the box can connect to it.
  `tailscale serve` forwards that port to your tailnet over HTTPS. Who on the tailnet can reach
  it is set by your Tailscale policy: people's devices can, CI runners can't
  (`runbook-deploy.md` §1b).
- **App:** every `/v1/budgets/<sync-id>/…` call still needs the `API_KEY` from
  `actual-http-api.env` in the `X-Api-Key` header.

This replaces the old public `actual-api.<domain>` host, whose only gate was the key plus
Cloudflare edge rules. That host is gone because nothing outside the server used it, and the
upstream service had shipped routes that skipped the key check (issue #48). If you set the
sidecar up before this change, follow [Removing the old public host](#removing-the-old-public-host)
once.

---

## Part 1 — Turn on HTTPS for your tailnet

`tailscale serve` uses a certificate for the server's tailnet name
(`household-os.<tailnet>.ts.net`). In the Tailscale admin console ▸ **DNS**:

1. **MagicDNS** is on (it is by default).
2. Under **HTTPS Certificates**, click **Enable HTTPS**.

> Certificates are logged publicly in Certificate Transparency, so this makes the name
> `household-os.<tailnet>.ts.net` public. It reveals nothing reachable: the address only
> answers inside your tailnet.

---

## Part 2 — Configure secrets on the server

### 2a. Generate an API key

```bash
openssl rand -hex 32
# e.g. a3f8c21d9b4e7f60a1c5d8e2b9f3a6c4d7e1b8f5a2c9d6e3b0f7a4c1d8e5b2f9
```

Copy this value — you'll need it in the env file and whenever you call the API.

### 2b. Create the env file on the server

SSH into the server and create `actual-http-api.env` from the example:

```bash
ssh root@household-os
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

## Part 3 — Deploy the sidecar

The service and its loopback port are in `infra/actual/docker-compose.yml`, so a deploy
(`runbook-deploy.md`) starts it. To start it by hand instead:

```bash
ssh root@household-os
cd /opt/household-os/actual

# Pull the pinned image (matches the version in docker-compose.yml)
docker compose pull actual-http-api
docker compose up -d actual-http-api

docker compose ps actual-http-api
# Expected: Up, with PORTS 127.0.0.1:5007->5007/tcp (never 0.0.0.0)

docker compose logs --tail=30 actual-http-api
# Should show it connecting to actual-server:5006 and syncing the budget.
# Final line should be something like: "Server listening on port 5007"
```

---

## Part 4 — Publish it to your tailnet

Still on the server:

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:5007
tailscale serve status
# https://household-os.<tailnet>.ts.net:8443 (tailnet only)
# |-- / proxy http://127.0.0.1:5007
exit
```

`--bg` makes it persistent: it survives reboots and Tailscale restarts. Port 8443, not 443, on
purpose: 443 on the server's tailnet address goes to Caddy, which ADR-0007 relies on for
debugging the origin directly.

To take it off the tailnet again: `tailscale serve --https=8443 off`.

---

## Part 5 — Verify

From your own machine, signed in to the tailnet (replace the placeholders with your values;
`tailscale serve status` on the server shows the exact URL):

**bash (macOS/Linux):**
```bash
API=https://household-os.<tailnet>.ts.net:8443
API_KEY=<your key from Step 2a>
SYNC_ID=<your Actual Sync ID>

# Should print a JSON array of budget months (e.g. ["2025-01","2025-02",...])
curl -sf -H "X-Api-Key: $API_KEY" "$API/v1/budgets/$SYNC_ID/months" | head -c 200

# Without the key: should print {"error":"Forbidden"} (HTTP 403 from actual-http-api)
curl -s "$API/v1/budgets/$SYNC_ID/months"
```

**PowerShell 7 (Windows):**
```powershell
$Api = "https://household-os.<tailnet>.ts.net:8443"
$ApiKey = "<your key from Step 2a>"
$SyncId = "<your Actual Sync ID>"

# Should print a JSON array of budget months
(Invoke-WebRequest -Uri "$Api/v1/budgets/$SyncId/months" -Headers @{ "X-Api-Key" = $ApiKey }).Content.Substring(0, 200)

# Without the key: should print 403 and {"error":"Forbidden"}
$r = Invoke-WebRequest -Uri "$Api/v1/budgets/$SyncId/months" -SkipHttpErrorCheck
$r.StatusCode; $r.Content
```

**Check it is not on the public internet.** From a device that is *not* on your tailnet (for
example a phone on mobile data with Tailscale off), the URL above should fail to connect.

**Read the API spec** (Swagger, which needs no key) at `$API/api-docs/` in a browser on the
tailnet, or on the server with `curl -s http://127.0.0.1:5007/api-docs/swagger.json | head -c 300`.

**Using it from a script:** point any HTTP client at `$API/v1` with the `X-Api-Key` header.
The same values work for running the Hub locally (`runbook-hub-updates.md` §4):
`ACTUAL_API_URL=$API/v1`.

---

## Removing the old public host

Only for installs from before ADR-0012, which had `actual-api.<domain>`. Do this once,
after the change is merged:

1. **Terraform:** confirm the HCP run (`runbook-terraform.md` §2). The plan should **destroy**
   `cloudflare_record.actual_api`, `cloudflare_origin_ca_certificate.actual_api`,
   `tls_cert_request.actual_api_origin` and `tls_private_key.actual_api_origin`, and **update**
   the two `cloudflare_ruleset` resources in place. If you had set `actual_api_subdomain` as a
   workspace variable in HCP, delete it (Terraform only warns about an undeclared variable).
2. **Deploy:** the merge deploys the new Caddyfile (no `actual-api` block) and starts the
   sidecar with its loopback port.
3. **Server cleanup:** the old cert, key and hostname line are no longer read; remove them.
   ```bash
   ssh root@household-os "rm -f /opt/household-os/actual/certs/actual-api-origin.* && sed -i '/^ACTUAL_API_HOST=/d' /opt/household-os/actual/.env"
   ```
4. Do Part 1 and Part 4 above, then Part 5 to check.
5. **Rotate the API key** (below). The old one was usable from the internet, so treat it as
   exposed. Update `ACTUAL_API_KEY` in `hub.env` with the new value.

---

## Version pinning and upgrades

The `docker-compose.yml` pins `actual-http-api` to a specific version tag (`26.12.1`). Don't go below 26.12.1: earlier versions served `GET /v1/budgets` and `GET /v1/actualhttpapiversion` without the API key.
The version number tracks Actual Budget's release — keep it in sync with `actual-server`:

```bash
# Check what actual-server is currently running:
ssh root@household-os "docker inspect actualbudget/actual-server:latest | grep -i 'org.opencontainers.image.version'"

# To upgrade actual-http-api, update the tag in docker-compose.yml and redeploy:
# Edit infra/actual/docker-compose.yml: change the tag to the new version, open a PR,
# merge it, and the deploy pipeline rolls it out (runbook-deploy.md).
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
ssh root@household-os
nano /opt/household-os/actual/actual-http-api.env
# Replace API_KEY= with the new value, save

# Same value for the Hub:
nano /opt/household-os/actual/hub.env
# Replace ACTUAL_API_KEY= with the new value, save

# Recreate both containers so they read the new values (restart doesn't re-read env files):
docker compose -f /opt/household-os/actual/docker-compose.yml up -d --force-recreate actual-http-api hub
exit

# Update any of your own scripts that use the old key.
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Can't connect to `https://household-os.<tailnet>.ts.net:8443` | Not on the tailnet, HTTPS not enabled (Part 1), or `serve` not running | `tailscale status` on your machine; `tailscale serve status` on the server; redo Part 4 |
| `502 Bad Gateway` from `tailscale serve` | `actual-http-api` not running, still starting, or not published on `127.0.0.1:5007` | `docker compose ps actual-http-api` should show `127.0.0.1:5007->5007/tcp`; `docker compose logs actual-http-api` |
| `403 {"error":"Forbidden"}` on all requests | Missing or wrong API key | Check `X-Api-Key` header matches `API_KEY` in `actual-http-api.env`; restart the container after changing the env file |
| Container starts but budget data is empty | First sync still running | Wait 30–60 seconds and retry — `@actual-app/api` downloads a full budget copy on first run |
| `ECONNREFUSED http://actual-server:5006` | `actual-server` not running, or `actual-http-api` started before it | `docker compose up -d actual-server` first; `depends_on` in `docker-compose.yml` should prevent this but `restart: unless-stopped` handles race conditions |
| Swagger at `/api-docs/swagger.json` returns 404 on the server | Older image version | Confirm image is `26.6.1` or later: `docker compose images actual-http-api` |
| Every budget request returns `500 "Unknown error while interacting with Actual Api"` | `actual-http-api` is older than `actual-server`: its bundled `@actual-app/api` can't open a budget written by a newer Actual | Bump the image tag to match the server's version (`docker compose exec actual-server node -e "console.log(require('./package.json').version)"` or Settings → About in Actual), then `docker compose pull actual-http-api && docker compose up -d actual-http-api` |
| Experimental endpoints return `501 Not Implemented` | `EXPERIMENTAL_OPERATIONS_ENABLED=false` (intentional) | This is expected. If you need these endpoints, set `EXPERIMENTAL_OPERATIONS_ENABLED=true` in `actual-http-api.env` and restart — understand the risk first (they use Actual internals that may change without notice) |
| Budget data is stale after a transaction | Sync runs on each API call | If data looks stale, check `docker compose logs actual-http-api` for sync errors; the most common cause is a wrong `ACTUAL_BUDGET_SYNC_ID` |
