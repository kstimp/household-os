# 0009 — actual-mcp tracks upstream `:latest`, guarded by automatic rollback

- **Status:** Accepted
- **Date:** 2026-12-09
- **Deciders:** Household OS owner
- **Amends:** ADR-0002 (supply-chain mitigation "pin a reviewed image tag rather than tracking
  `latest` blindly")
- **Related:** ADR-0010 (continuous deployment), `infra/actual/deploy.sh`,
  `docs/runbook-deploy.md`, `docs/runbook-mcp-updates.md`

## Context

ADR-0002 accepted `agigante80/actual-mcp-server` with a single-maintainer supply-chain risk and
mitigated it by pinning a reviewed semver tag. In practice upstream ships several releases a
week: the repo went from a 0.27.1 pin (early November) to an upstream 0.42.1 within about a
month, 324 commits. Reviewing every bump by hand isn't sustainable for one operator, so the
pin goes stale. A stale pin is its own risk: the bundled `@actual-app/api` drifts behind
`actual-server` (which already tracks `:latest`), and upstream fixes, security fixes included,
never arrive.

## Decision

- `docker-compose.yml` uses `ghcr.io/agigante80/actual-mcp-server:latest`. Upstream publishes
  this as its **stable release channel** (at the time of writing it points to the same digest
  as `0.42.1`). It is distinct from `development`, the pre-release channel, which we never use.
- The image is pulled **only by the deploy pipeline** (ADR-0010): nightly, and on every
  deploy. It is never pulled by an unattended `docker compose up`, a Watchtower-style agent,
  or `restart`.
- Each pull is guarded by `deploy.sh`:
  1. Pre-deploy backup of Actual's data to R2, under its own prefix.
  2. The current image is held under a local tag (`household-os-rollback/actual-mcp:previous`).
  3. After rollout, the container must report `healthy` within 4 minutes.
  4. If it doesn't, the script reverts to the held image and the workflow run fails, which
     notifies the owner.
  A bad release therefore costs one failed nightly run and an email, not an outage. While
  upstream stays broken, every nightly run rolls back again.

## Alternatives considered

| Option | Verdict |
|---|---|
| **`:latest` + pipeline pull + health-gated rollback** (chosen) | No manual review work. Every change is backed up and reversible, and failures are loud. |
| Keep the reviewed semver pin (ADR-0002 status quo) | The safest per release, but it demonstrably doesn't happen. A pin months behind is worse than a fresh, guarded release. |
| Dependabot/Renovate PRs bumping the pin, auto-merged | Keeps the version in git and the history reviewable. But PR-per-release noise at this cadence, and auto-merging gives the same trust as `:latest`. Worth revisiting if we want git to record which version ran when. |
| Pin by digest, bumped by a bot | Strongest reproducibility, but the same noise problem plus unreadable diffs. |
| Watchtower on the box | Pulls outside the pipeline: no backup first, no rollback, failures are silent. Rejected. |

## Consequences

- **Trust widens.** Every upstream release now reaches a process that holds the Actual
  password and E2E key, with write access, within a day and without a human read of the
  diff. The health check proves the server *starts*, not that it behaves. Upstream's own CI and
  E2E suite is what we now rely on for behaviour. The pre-deploy backup bounds the damage of a
  bad write (restore per `runbook-actual-updates.md`).
- **Breaking config changes are caught, not handled.** An env var renamed or newly required
  makes upstream refuse to start, so the release rolls back and the run goes red. The fix is
  still manual: read the release notes, edit `mcp.env`, then re-run the workflow.
- **Behaviour changes that don't fail health** pass through. For example, 0.3x flipped the
  default tool surface to "compact" (15 tools instead of 85). MCP clients discover tools
  dynamically, so this was harmless, but similar changes won't always be.
- **Which version ran when** is in the deploy job logs (the digest is printed on every run) and
  on R2 (one backup per deploy), not in git.

**Revisit** if a release ever gets past the health check and misbehaves. The likely move is the
Renovate option above, or an authenticated smoke test in the pipeline (an OIDC token for CI).
