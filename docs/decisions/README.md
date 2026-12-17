# Decision Log

Architecture Decision Records (ADRs) for Household OS. Each entry captures a
decision that was non-obvious, had real alternatives, and would otherwise get
re-litigated later. Newest decisions get the next number.

Format per record: **Context → Decision → Alternatives considered → Consequences**.
Status is one of `Proposed`, `Accepted`, `Superseded by NNNN`.

| # | Decision | Status | Date |
|---|---|---|---|
| [0001](0001-hosting-provider.md) | Hosting provider: Hetzner Cloud VPS | Accepted | 2026-06-11 |
| [0002](0002-mcp-budget-server.md) | AI budget access via a write-capable MCP server (amends §2.6 read-only finance rule) | Accepted | 2026-06-13 |
| [0003](0003-mcp-oidc-auth.md) | OIDC for the MCP budget server via CF Access — withdrawn; see ADR-0004 | Superseded by 0004 | 2026-06-16 |
| [0004](0004-mcp-google-oidc.md) | MCP budget server: Google as direct OIDC issuer; enables Claude App | Superseded by 0005 | 2026-06-22 |
| [0005](0005-mcp-auth-issuer-reeval.md) | MCP auth issuer: use Cloudflare Access SaaS-OIDC (Google-direct kept as rollback) | Accepted | 2026-07-20 |
| [0006](0006-tailscale-admin-access.md) | Admin SSH over Tailscale; close public port 22 | Accepted | 2026-08-03 |
| [0007](0007-origin-cloudflare-only.md) | Origin reachable only through Cloudflare (firewall allowlist of Cloudflare IPs) | Accepted | 2026-10-19 |
| [0008](0008-hub-backend-python.md) | Start the Hub backend in Python/FastAPI via the actual-http-api sidecar (amends §3.1) | Accepted | 2026-10-20 |
| [0009](0009-mcp-track-latest.md) | actual-mcp tracks upstream `:latest`, guarded by automatic rollback (amends 0002) | Accepted | 2026-12-09 |
| [0010](0010-continuous-deployment.md) | Continuous deployment: merge to `main` deploys, via GitHub Actions over Tailscale | Accepted | 2026-12-09 |
| [0011](0011-terraform-hcp-vcs-runs.md) | Terraform runs in HCP Terraform, VCS-driven: plan on PR, confirmed apply on merge | Accepted | 2026-12-09 |
| [0012](0012-actual-api-tailnet-only.md) | actual-http-api is tailnet-only (`tailscale serve`), not a public host | Accepted | 2026-12-17 |
