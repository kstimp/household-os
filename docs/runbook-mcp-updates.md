# Runbook: updating the MCP Budget Server

**Stack:** `infra/actual/docker-compose.yml` on the Hetzner VPS at `/opt/household-os/actual`
**Data:** `/mnt/data/actual-mcp` (persistent volume — local synced budget copy)
**Verify:** `docker compose ps` shows `actual-mcp` as `Up`

This covers updating the **MCP Budget Server** (`ghcr.io/agigante80/actual-mcp-server`) container. It does **not** cover updates to the core Actual Budget server (see [`runbook-actual-updates.md`](runbook-actual-updates.md)) or OS security patches (see [`runbook-os-updates.md`](runbook-os-updates.md)).

> **Updates are automatic.** The compose file tracks upstream's stable `:latest` channel
> ([ADR-0009](decisions/0009-mcp-track-latest.md)). The deploy pipeline
> ([`runbook-deploy.md`](runbook-deploy.md)) pulls it nightly and does three things on every
> pull: backs up Actual first, health-checks the new container, and rolls back to the previous
> image if it isn't healthy. The manual backup → edit tag → pull steps that used to be here are
> gone. Use this runbook to **verify** after an update (§3), to **pin** a version when upstream
> is broken (§4), and for troubleshooting (§5).

The `actual-mcp` container holds critical credentials (your Actual Budget password and end-to-end encryption key) and has read/write access to your financial data. The pipeline proves a new release *starts*, not that it *behaves*. Skim upstream's [releases](https://github.com/agigante80/actual-mcp-server/releases) now and then, and run §3 after a release that touches auth or writes.

Set the server IP locally:

```bash
IP=$(cd infra/terraform && terraform output -raw server_ipv4)
```

### What happened last night?

The nightly **Deploy** run in GitHub Actions logs the image it ended on
(`actual-mcp image: …@sha256:…`). A red run with `rolled back and healthy` means upstream
published a release that doesn't start with your `mcp.env`. See `runbook-deploy.md` §3.

On the server:
```bash
ssh root@$IP "cd /opt/household-os/actual && docker compose images actual-mcp && docker compose logs --tail=50 actual-mcp"
```

---

## 3 — Verification (Smoke Tests)

Since the MCP server acts as an OIDC provider client and handles write-back requests, verify that authentication and basic tools work correctly after the bump.

### 3a. OIDC / Auth Check
Verify that your configured AI clients (Claude.ai web, Claude Desktop, or Claude Code) can still authenticate.
1. Open your AI client of choice.
2. Run a read command: `List my accounts and balances.`
3. If it returns the list of accounts with correct balances, OIDC validation is functioning.
4. If the client gets a 401/403 or fails to connect, check the VPS container logs:
   ```bash
   ssh root@$IP 'docker compose -f /opt/household-os/actual/docker-compose.yml logs --tail=40 actual-mcp'
   ```

### 3b. Read / Write Smoke Test
1. Ask the AI client to add a test transaction:
   * **Prompt:** `"Add a $1.00 transaction in my Cash account today with payee 'MCP Update Smoke Test' and category 'Uncategorized'."`
2. Open the Actual Budget web application in your browser (`https://budget.yourdomain.com`).
3. Verify that the transaction has appeared in the Cash account.
4. Ask the AI client to delete the test transaction:
   * **Prompt:** `"Delete the $1.00 transaction with payee 'MCP Update Smoke Test' that we just created."`
5. Verify in the web UI that the transaction has been removed.

---

## 4 — Rollback plan

The pipeline rolls back on its own when a new image fails its health check. Do this when a
release **starts but misbehaves**, or upstream stays broken.

### 4a. Pin a known-good version
Pin the image to the last good digest (from an earlier Deploy run's log) or to a semver tag,
through a PR. The steps are in [`runbook-deploy.md` §4b](runbook-deploy.md#4b-pin-actual-mcp-to-a-known-good-version).
Unpin (back to `:latest`) once upstream has a fix.

### 4b. Clear synced cache (if needed)
If the new version of the MCP server modified the local database sync files in `/mnt/data/actual-mcp` in an incompatible way, clear the cached files to force a clean download from the Actual server:
```bash
docker compose stop actual-mcp
rm -rf /mnt/data/actual-mcp/*
docker compose start actual-mcp
docker compose logs -f actual-mcp  # watch it download and sync the budget
```

### 4c. Restore Actual Budget data (only if MCP wrote bad data)
If the MCP server successfully connected but wrote corrupted or incorrect transactions to Actual, restore the pre-deploy backup the pipeline took just before that update (`actual-predeploy/` on R2):
```bash
BACKUP_PREFIX=actual-predeploy /opt/household-os/actual/restore.sh actual-<timestamp>.tar.gz
```

---

## 5 — Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| OIDC/JWT parse error / 401 Unauthorized | Google OIDC client configuration changed, or the updated MCP server handles claims differently | Verify OIDC client parameters in `mcp.env`. Check the MCP server log outputs for signature/audience mismatch info. |
| Sync loop / `@actual-app/api` crash | The new MCP server's internal API library is incompatible with the running Actual Budget version | Roll back the MCP server. Consider upgrading the Actual Budget server first per [`runbook-actual-updates.md`](runbook-actual-updates.md), then retry the MCP upgrade. |
| Container status is "Exit 1" | Missing environment variables or syntax error in `mcp.env` | Run `docker compose logs actual-mcp` to locate startup errors. Check configuration parameters against `mcp.env.example`. |
| Client requests return stale or cached data | Local SQLite cache out of sync | Clear the SQLite cache on the host: stop `actual-mcp`, run `rm -rf /mnt/data/actual-mcp/*`, and start it again. |
