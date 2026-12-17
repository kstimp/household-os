# 0012 — actual-http-api is tailnet-only, not a public host

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** Household OS owner
- **Related:** ADR-0006 (Tailscale admin plane), ADR-0007 (origin reachable only through
  Cloudflare), ADR-0008 (Hub reads Actual through actual-http-api); issues #35, #48;
  `docs/install-actual-http-api.md`

## Context

`actual-http-api` wraps `@actual-app/api` in REST with full CRUD on the budget. It was served
publicly at `actual-api.<domain>`, with no Cloudflare Access app (programmatic clients can't do
browser SSO). Its gate was a single static `API_KEY`, plus Cloudflare edge rules: a rate limit
and a WAF block-list for routes that skipped the key check (#35, #48).

Two things made that a poor trade:

- **Nothing outside the server used it.** The Hub, its only consumer, calls it over the compose
  network. The public host existed in case the owner wanted to script against the budget
  from their own machine later.
- **The gate is a block-list in front of a third-party API.** Upstream has already shipped
  routes that skipped the key (#48). Any new keyless route is public until someone notices it
  and adds it to the WAF rule. The repo is public, so the host name, the gate and the history
  of that bug are all easy to find.

## Decision

Remove the public host. `actual-http-api` is reachable only:

- **from inside the server:** the Hub over the compose network, as before; and
- **over the tailnet:** the container port is published on the host's loopback
  (`127.0.0.1:5007`), and `tailscale serve --https=8443` forwards it to the tailnet with a
  `*.ts.net` certificate.

The `API_KEY` still applies to every budget route. Port 8443, not 443, because 443 on the
tailnet address is how ADR-0007 debugs Caddy directly.

Terraform drops the DNS record, the origin cert and key, the `actual_api_*` outputs and the
`actual_api_subdomain` variable. It also drops the `/v1/*` part of the edge rate limit and the
actual-api part of the WAF rule. The MCP host's rules are unchanged.

## Alternatives considered

| Option | Verdict |
|---|---|
| **Tailnet-only via `tailscale serve`** (chosen) | Programmatic access from the owner's machines still works. The network itself is the allow-list: nothing on the internet can connect at all. No secret beyond the API key. `serve` keeps no state outside Tailscale and survives reboots. |
| Keep the public host as is | Leaves a full-CRUD finance API on the internet behind a static key and a block-list, for a client that doesn't exist yet. |
| Public host behind a Cloudflare Access service token | Works for non-browser clients (`CF-Access-Client-Id`/`Secret` headers), and it is the right answer if a third-party cloud service ever needs the API. Otherwise it is a second shared secret to manage, for no gain over the tailnet. |
| SSH tunnel to the loopback port | Same reach as `serve` but needs a tunnel opened before every use. `serve` is set up once. |

## Consequences

- **Exposure:** the API is no longer reachable from the internet. Swagger and any keyless
  routes are visible only to tailnet devices that the Tailscale policy allows: people's
  devices, not `tag:ci` (the policy test in `runbook-deploy.md` §1b now denies 8443).
- **One-time steps on existing installs:** enable HTTPS certificates in the tailnet, run
  `tailscale serve`, delete the old cert files and `.env` line, and rotate the API key, which
  was usable from the internet until now (`install-actual-http-api.md`, "Removing the old
  public host").
- **The tailnet name becomes public** in Certificate Transparency logs
  (`household-os.<tailnet>.ts.net`). It points only at a tailnet address.
- **A third-party cloud service** (Zapier, a hosted dashboard) can't reach the API. If that is
  ever needed, add a public host behind a Cloudflare Access service-token policy (table
  above). Don't go back to the key alone.
