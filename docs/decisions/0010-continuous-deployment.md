# 0010 — Continuous deployment: merge to `main` deploys, via GitHub Actions over Tailscale

- **Status:** Accepted (inert until the one-time setup in `runbook-deploy.md` §1 is done)
- **Date:** 2026-12-09
- **Deciders:** Household OS owner
- **Related:** ADR-0006 (admin SSH over Tailscale), ADR-0009 (actual-mcp tracks `:latest`),
  `.github/workflows/{ci,deploy}.yml`, `infra/actual/deploy.sh`, `docs/runbook-deploy.md`

## Context

Every deploy was a hand-run sequence: `scp` four directories, SSH in, re-apply real hostnames
to the Caddyfile with `sed`, `docker compose build/up`, and remember `caddy reload`. Each
runbook carried its own copy of these steps, and they drifted. Merged PRs sat undeployed until
someone found time, and there was no CI, so nothing checked a PR before merge.

## Decision

**Git workflow (trunk-based, one environment):**

```
feature branch ──PR──▶ CI (ci.yml) ──merge──▶ main ──▶ Deploy (deploy.yml) ──▶ VPS
                                                 ▲
                         nightly 04:41 UTC ──────┤  (picks up actual-mcp:latest, ADR-0009)
                         Actions ▸ Run workflow ─┘  (manual redeploy)
```

- **A merge to `main` that touches `infra/{actual,hub,college,landing}/**` deploys that
  commit.** There's no staging environment and no release tags: `main` *is* production.
  Docs-only merges don't deploy.
- **Rollback is `git revert`** of the merged PR, merged like any other change, which
  deploys the previous state. The exception is the actual-mcp image, which rolls back on
  its own (ADR-0009).
- CI runs on every PR: Hub `pytest`, college `npm ci`, `docker compose config`, a Caddyfile
  parse, `shellcheck`, and `terraform fmt`/`validate`. The deploy workflow runs the same
  CI on the commit first and deploys only if it passes.

**Transport:** the GitHub runner joins the tailnet as an ephemeral `tag:ci` node using
**workload identity federation**: the job's GitHub OIDC token is exchanged for a Tailscale
auth key, and the trust policy accepts only this repository's `production` environment.
No Tailscale secret is stored in GitHub. The runner then uses Tailscale SSH to reach the server (`tag:server`). It uploads a tarball
of the four `infra/` directories to `/opt/household-os/releases/<sha>/` and runs that release's
`actual/deploy.sh`.

**Rollout (`deploy.sh`, on the server):**
1. Preflight, which refuses before changing anything: `.env` hostnames are set, the new
   compose file validates against the live env files, and the new Caddyfile validates with
   the real certs.
2. Install the files.
3. Pull the auto-updated images and back up to R2.
4. Build, then `up -d`, then reload Caddy.
5. Health-check every service, with automatic rollback for auto-updated images.

**Caddyfile hostnames move to `.env`** (`{$BUDGET_HOST}` etc., passed in by compose). The
Caddyfile is then the same in git and on the server and can be shipped as-is. This replaces
the per-runbook `sed` edits.

## Alternatives considered

| Option | Verdict |
|---|---|
| **GH Actions + Tailscale SSH** (chosen) | Fits ADR-0006: no public port 22, no long-lived SSH key in GitHub, access revocable in one ACL. Runs and failures are visible in GitHub, with email on failure. |
| GH Actions + SSH key, port 22 open to GitHub's IP ranges | Undoes ADR-0006. GitHub's ranges are huge and shared. Rejected. |
| Pull-based agent on the VPS (cron `git pull` + deploy) | No inbound access at all, but the box needs a GitHub read credential, failures are silent unless we build alerting, and "what's deployed" is invisible from GitHub. |
| Self-hosted runner on the VPS | The runner executes workflow code, so anything that can change a workflow can run code on the box that holds the finance credentials. Too much trust for a family box. |
| Watchtower / auto-pull agent | Covers images only, not repo changes. No backup or rollback. |
| Staging environment | A second VPS, plus Actual and Cloudflare setup, for a family app. Not worth it. The preflight and health-gated rollback cover the main risks. |

## Consequences

- **GitHub becomes part of the admin plane.** Whoever can push to `main`, or edit a workflow
  that runs in the `production` environment, can run commands as root on the server. Mitigations:
  - Branch protection on `main` that requires PRs and CI.
  - The `production` environment restricted to `main`.
  - No stored Tailscale credential. The federated trust is bound to the `production`
    environment, which only `main` can use.
  - The ACL lets `tag:ci` reach only `tag:server` port 22.
  - Deleting the trust credential in Tailscale cuts access at once.
- **Secrets stay on the server.** `*.env`, `.env` and `certs/` are never in the release, and
  the workflow never reads them.
- **Terraform is not automated (yet).** State is in the HCP Terraform workspace
  `household-os`, but its execution mode is Local: plans and applies run on the operator's
  machine against a local `terraform.tfvars`, so no provider tokens are uploaded. AGENTS.md
  also forbids applying an unreviewed plan. Infra changes stay a manual `plan` then `apply`,
  and CI only checks formatting and validity. The natural next step is HCP's VCS-driven
  workflow, which gives a speculative plan on each PR and an apply after merge, confirmed in
  HCP. It needs the provider tokens moved into HCP workspace variables, which is a separate
  decision.
- **actual-server and actual-http-api upgrades stay deliberate** (`upgrade.sh`). The pipeline
  pulls only images in `deploy.sh`'s `AUTO_UPDATE` list, which is only `actual-mcp`, because
  actual-http-api has to track the Actual version and the Hub depends on it.
- **Every deploy takes an R2 backup**, with Actual paused for under a second, so a nightly
  run with nothing new still writes one. These backups go under their own prefix
  (`actual-predeploy/`, 14 kept) so they never push out the weekly ones.
- **Files deleted from the repo are not deleted on the server** (copy-over, not mirror). That
  keeps server-only files safe, and stale files are harmless.
- **Release history:** `/opt/household-os/releases/` keeps the last 5 releases, and
  `.deployed-release` names the current one.
