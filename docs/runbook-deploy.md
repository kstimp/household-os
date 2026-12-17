# Runbook: continuous deployment

**What deploys:** `infra/actual`, `infra/hub`, `infra/college`, `infra/landing`, from `main`, to `/opt/household-os` on the VPS
**How:** `.github/workflows/deploy.yml`, then the runner joins the tailnet, then Tailscale SSH, then `infra/actual/deploy.sh` runs on the server
**When:** a merge to `main` touching those paths · nightly at 04:41 UTC · Actions ▸ Deploy ▸ Run workflow
**Not covered:** Terraform (its own HCP pipeline, `runbook-terraform.md`), `actual-server` / `actual-http-api` version upgrades (still `upgrade.sh`, see `runbook-actual-updates.md`)

Why it's shaped this way: [ADR-0010](decisions/0010-continuous-deployment.md). Why `actual-mcp`
follows `:latest`: [ADR-0009](decisions/0009-mcp-track-latest.md).

---

## The release flow

```
git switch -c my-change      # work on a branch
git push                     # open a PR  ──▶  CI runs (tests, compose/Caddy/shell/terraform checks)
merge the PR                 # main moves ──▶  Deploy runs: CI again, then the rollout
```

- **Deploying = merging to `main`.** No tags, no staging. Docs-only merges don't deploy.
- **Rolling back = reverting.** On GitHub, open the merged PR and click **Revert**, then merge the
  revert PR. That deploys the previous state.
- **The nightly run** redeploys `main` unchanged, so its only effect is to pull a new
  `actual-mcp:latest` if there is one. If the new image isn't healthy it's rolled back
  automatically and the run goes red. GitHub emails you about failed runs by default.
- **Manual redeploy:** GitHub ▸ Actions ▸ Deploy ▸ **Run workflow** (branch `main`).

What `deploy.sh` does, in order (any failure stops it):

1. **Preflight.** `.env` hostnames are set, the new `docker-compose.yml` validates, and the new
   Caddyfile validates with the real certs. *Nothing is changed if this fails.*
2. Copy the release over `/opt/household-os/{actual,hub,college,landing}`. Server-only files
   (`.env`, `*.env`, `certs/`) are left alone.
3. Hold the running `actual-mcp` image under a local rollback tag, then pull `actual-mcp:latest`.
4. Back up to R2 (`actual-predeploy/`, last 14 kept, separate from the weekly set).
5. `docker compose build` → `up -d --remove-orphans` → `caddy reload`.
6. Wait up to 4 min for every service to be healthy or running. If `actual-mcp` came up on a
   new image and isn't healthy, put it back on the held image. Either way an unhealthy service
   fails the run.

---

## 1 — One-time setup

The workflow is inert until step 1d. You can merge the PR that added it before doing any of this.

### 1a. Hostnames for the Caddyfile (`.env` on the server)

The Caddyfile reads its site addresses from `/opt/household-os/actual/.env`. Create it from
Terraform's outputs:

**bash (macOS/Linux):**
```bash
cd infra/terraform
IP=$(terraform output -raw server_ipv4)
cat <<EOF | ssh root@$IP "cat > /opt/household-os/actual/.env"
BUDGET_HOST=$(terraform output -raw budget_host)
MCP_HOST=$(terraform output -raw mcp_host)
COLLEGE_HOST=$(terraform output -raw college_host)
LANDING_HOST=$(terraform output -raw landing_host)
EOF
ssh root@$IP "cat /opt/household-os/actual/.env"
```

**PowerShell 7 (Windows):**
```powershell
cd infra\terraform
$IP = (terraform output -raw server_ipv4).Trim()
@"
BUDGET_HOST=$(terraform output -raw budget_host)
MCP_HOST=$(terraform output -raw mcp_host)
COLLEGE_HOST=$(terraform output -raw college_host)
LANDING_HOST=$(terraform output -raw landing_host)
"@ -replace "`r", "" | ssh root@$IP "cat > /opt/household-os/actual/.env"
ssh root@$IP "cat /opt/household-os/actual/.env"
```

Check the values match the hostnames in the **live** Caddyfile
(`ssh root@$IP "grep -E '^[^#[:space:]].* \{' /opt/household-os/actual/Caddyfile"`). Those are
what's serving today. If you've lost track of a hostname, use the live Caddyfile's value, not
Terraform's.

### 1b. Tailscale: tag the server, enable Tailscale SSH, allow CI

1. On the server, enable Tailscale SSH (`install-tailscale.md` §6a) if you haven't already:
   `ssh root@$IP "tailscale set --ssh"`.
2. In the Tailscale admin console go to **Access controls** and make the policy match the
   following. It's the default policy with CI added, with one change. The default allow-all
   grant (`"src": ["*"]`) also covers **tagged** devices, so it would let CI runners reach every
   device on the tailnet, on every port. Here the allow-all is for **people** only
   (`autogroup:member`), so your own access doesn't change and CI gets exactly one thing: SSH
   to the server.
   ```jsonc
   {
   	"tagOwners": {
   		"tag:server": ["autogroup:admin"],
   		"tag:ci":     ["autogroup:admin"],
   	},

   	"grants": [
   		// People's devices: unrestricted, as in the default policy.
   		{"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]},
   		// Deploy runners: only SSH, only to the server.
   		{"src": ["tag:ci"], "dst": ["tag:server"], "ip": ["tcp:22"]},
   	],

   	"ssh": [
   		// Default rule: SSH into your own devices (check mode).
   		{
   			"action": "check",
   			"src":    ["autogroup:member"],
   			"dst":    ["autogroup:self"],
   			"users":  ["autogroup:nonroot", "root"],
   		},
   		// Tagging the server takes it out of autogroup:self, so keep your access explicitly.
   		{
   			"action": "check",
   			"src":    ["autogroup:admin"],
   			"dst":    ["tag:server"],
   			"users":  ["autogroup:nonroot", "root"],
   		},
   		// Deploys: non-interactive, root, server only.
   		{
   			"action": "accept",
   			"src":    ["tag:ci"],
   			"dst":    ["tag:server"],
   			"users":  ["root"],
   		},
   	],

   	// Checked on every save: a policy that breaks these is rejected, not applied.
   	"tests": [
   		{"src": "tag:ci", "accept": ["tag:server:22"], "deny": ["tag:server:443", "tag:server:80", "tag:server:8443"]},
   	],
   	"sshTests": [
   		{"src": "tag:ci", "dst": ["tag:server"], "accept": ["root"]},
   	],
   }
   ```
   If you've already customised your policy, merge these keys into it instead of replacing it,
   and keep the rule that the only grant for `tag:ci` is `tag:server` on `tcp:22`. (Port 8443
   in the test is the tailnet-only actual-http-api, `install-actual-http-api.md` Part 4. CI must
   never reach it.)

   Once the server is tagged it can't *open* connections to your laptops or phones. Replies to
   connections you open still work, and nothing in the stack needs the server to reach your
   devices.

   **Order matters, so you don't lock yourself out:** save the policy first (the server isn't
   tagged yet, so nothing changes), then do step 3, then step 4, and only then step 5.
3. **Machines** ▸ `household-os` ▸ **Edit ACL tags** ▸ add `tag:server`. Tagged nodes don't key-expire,
   which is what an always-on server wants. The machine should now show **Expiry disabled**.
   Leave key expiry on for laptops and phones. CI runners are ephemeral and remove themselves.
4. Check your own access still works: `ssh root@household-os "hostname"`. Check mode asks you to
   re-authenticate in the browser. If it fails, remove the tag. Your OpenSSH key and the Hetzner
   console remain break-glass paths (`install-tailscale.md` §7).
5. **Settings** ▸ **Trust credentials** ▸ add a credential of type **OpenID Connect** (workload
   identity federation). This lets the workflow trade GitHub's own short-lived OIDC token for a
   Tailscale auth key, so no Tailscale secret is stored in GitHub.
   - **Issuer:** GitHub Actions (`https://token.actions.githubusercontent.com`)
   - **Subject:** `repo:kstimp/household-os:environment:production`. Only jobs running in this
     repo's `production` environment can join, which ties it to the `main`-only rule in §1c.
   - **Scope:** Keys ▸ Auth Keys: **Write**, tag `tag:ci`

   Copy the **client ID** and **audience** it shows. Neither is secret.

### 1c. GitHub: environment, secrets, branch protection

In the repository, go to **Settings**:

1. **Environments** ▸ **New environment** ▸ `production`.
   - **Deployment branches and tags** ▸ *Selected branches* ▸ add `main`.
   - **Environment variables:** `TS_CLIENT_ID` and `TS_AUDIENCE` (from 1b.5). These are
     variables, not secrets: the deploy needs **no** GitHub secrets.
2. **Branches** (or **Rules ▸ Rulesets**) ▸ protect `main`: require a pull request, and require
   these status checks: `Hub tests`, `College app installs`, `Compose, Caddyfile and scripts`,
   `Terraform fmt + validate` (plus the HCP Terraform check, `runbook-terraform.md` §1c). They
   appear in the list after CI has run once on a PR.

### 1d. Turn it on and run the first deploy

1. In the `production` environment, add the **variable** `DEPLOY_HOST` = `household-os` (the
   server's MagicDNS name). The deploy job only runs once this exists.
2. **Actions** ▸ **Deploy** ▸ **Run workflow** on `main`. Watch the **Roll out** step's log.
3. If you've been editing the server's Caddyfile by hand, this first deploy replaces it with the
   templated one. The preflight validates it with your `.env` before anything is touched.

---

## 2 — Verify a deploy

- The **Roll out** step ends with `Deploy complete` and prints the `actual-mcp` image digest.
- On the server: `cat /opt/household-os/.deployed-release` shows the deployed commit SHA, and
  `docker compose -f /opt/household-os/actual/docker-compose.yml ps` shows all services `Up`
  (`healthy` where a healthcheck exists).
- Load the apex page: the Money card says "Updated N min ago".
- After an `actual-mcp` update, the auth/read smoke test in `runbook-mcp-updates.md` §3 is
  still worth a look when you next use Claude with your budget. The pipeline only proves the
  server *starts*.

### 2a. Workflow actions are pinned to commit SHAs

Every `uses:` line in `ci.yml` and `deploy.yml` names a full commit SHA, with the version in a
comment (`actions/checkout@<sha> # v4.4.0`). A tag like `@v4` can be moved by whoever controls
the action's repo, and the deploy job runs with an OIDC token that reaches the server as root
over Tailscale SSH. A SHA can't be moved.

- **Updates:** Dependabot (`.github/dependabot.yml`) opens a grouped PR weekly when an action
  has a new release. Check the release notes linked in the PR before merging, especially for
  `tailscale/github-action`.
- **Adding an action:** pin it the same way. To find the SHA for a tag:
  `git ls-remote --tags https://github.com/<owner>/<repo>.git <tag>` (for an annotated tag,
  use the `^{}` line).

## 3 — When a run fails

| Log says | Meaning | Do |
|---|---|---|
| `ERROR: … is empty in …/.env` or `still a placeholder` | §1a not done or incomplete | Fix `.env`, re-run the workflow. Nothing was changed. |
| `new docker-compose.yml does not validate` | A compose change references something missing on the server (often a new `*.env` file) | Create the file per the relevant install doc, re-run. Nothing was changed. |
| `new Caddyfile does not validate` | Bad Caddyfile change or a missing cert | Fix in a PR (or add the cert), re-run. Nothing was changed. |
| `actual-mcp: … rolled back and healthy` | Upstream released an `actual-mcp` image that doesn't start with your config | Read `docker compose logs actual-mcp` in the run log and upstream's release notes. Usually a renamed or newly required env var, so edit `mcp.env` on the server and re-run. Until then every nightly run rolls back again (red but harmless). |
| `ROLLBACK FAILED` / `STILL unhealthy after rollback` | `actual-mcp` is down | §4b. |
| `<service>: not healthy` (not actual-mcp) | A repo change broke a service | Revert the PR (§4a), or fix forward. |
| Job fails at **Join tailnet** | The trust credential's subject doesn't match (e.g. the job isn't running in `production`), it was revoked, or `TS_CLIENT_ID`/`TS_AUDIENCE` are wrong | Re-check §1b.5 and the environment variables. |
| `Permission denied` on SSH | The `ssh` ACL rule or the server's `tag:server` tag changed | Re-check §1b.2–3. |
| Deploy job is green but only **Check setup** ran (notice: `DEPLOY_HOST isn't set`) | The `DEPLOY_HOST` variable is missing from the `production` environment, or is misspelled | §1d. |

## 4 — Rollback

### 4a. A repo change
Revert the merged PR on GitHub and merge the revert. That deploys the previous state. If
GitHub/Actions is down, run any kept release by hand:
```bash
ssh root@$IP "ls -t /opt/household-os/releases/"
ssh root@$IP "/opt/household-os/releases/<sha>/actual/deploy.sh /opt/household-os/releases/<sha>"
```

### 4b. Pin `actual-mcp` to a known-good version
Find the last good digest in an earlier run's log (`actual-mcp image: …@sha256:…`), or pick a
semver tag from upstream's releases. Then, in a PR, change the image in
`infra/actual/docker-compose.yml` to `ghcr.io/agigante80/actual-mcp-server@sha256:<digest>`
(or `:X.Y.Z`) and merge. Switch it back to `:latest` once upstream is fixed. In an emergency
you can make the same edit directly in `/opt/household-os/actual/docker-compose.yml` and run
`docker compose up -d actual-mcp`, but the next deploy overwrites it.

### 4c. Bad data written by a new `actual-mcp`
Restore Actual from the pre-deploy backup taken by that run. These live in
`actual-predeploy/` on R2, timestamped just before the rollout:
```bash
ssh -t root@$IP "BACKUP_PREFIX=actual-predeploy /opt/household-os/actual/restore.sh actual-<timestamp>.tar.gz"
```
(Same command in PowerShell. With no archive name, it restores the newest.)
