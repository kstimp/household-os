# ---- Provider credentials -------------------------------------------------

variable "hcloud_token" {
  description = "Hetzner Cloud API token (Project > Security > API Tokens, Read & Write)."
  type        = string
  sensitive   = true
}

variable "cloudflare_api_token" {
  description = <<-EOT
    Cloudflare API token scoped to: Zone:DNS:Edit, Account:Access (Apps & Policies):Edit,
    Account:Access (Orgs, Identity Providers & Groups):Read (to look up the Google IdP),
    Account:Workers R2 Storage:Edit, Zone:SSL and Certificates:Edit (for the Origin cert),
    Zone:Zone WAF:Edit (for the edge rate-limit and custom WAF rulesets, issue #35),
    Zone:Zone Settings:Edit (for the zone TLS settings: Full strict, HSTS, issue #34).
  EOT
  type        = string
  sensitive   = true
}

variable "cloudflare_account_id" {
  description = "Cloudflare account ID (dashboard sidebar, or `Manage Account`)."
  type        = string
}

variable "cloudflare_zone_id" {
  description = "Zone ID for your household domain."
  type        = string
}

# ---- Naming / DNS ---------------------------------------------------------

variable "domain" {
  description = "Apex household domain, e.g. example.com."
  type        = string
}

variable "budget_subdomain" {
  description = "Subdomain Actual is served at. Final host = <budget_subdomain>.<domain>."
  type        = string
  default     = "budget"
}

variable "mcp_subdomain" {
  description = <<-EOT
    Subdomain the AI-facing MCP budget server is served at (ADR-0002). Final host =
    <mcp_subdomain>.<domain>. NOTE: unlike the budget host, this one is deliberately
    NOT behind an interactive Cloudflare Access app — the gate is the MCP server's own
    Bearer/OIDC auth, because an MCP client is a non-browser client that an interactive
    Access app would block. There is no Access app on the MCP origin at all; the
    ADR-0003 service-token app was removed because its bypass policy made it a no-op
    (issue #36).
  EOT
  type        = string
  default     = "mcp-budget"
}

variable "actual_api_subdomain" {
  description = <<-EOT
    Subdomain the Actual HTTP REST API sidecar is served at. Final host =
    <actual_api_subdomain>.<domain>. Like the MCP host, this is NOT behind Cloudflare
    Access — programmatic API clients can't do browser SSO. The gate is the API_KEY
    in actual-http-api.env. See docs/install-actual-http-api.md.
  EOT
  type        = string
  default     = "actual-api"
}

variable "edge_rate_limit_requests_per_10s" {
  description = <<-EOT
    Requests per 10 s one IP may send (per Cloudflare data center) to the MCP endpoint
    (the /http path) and actual-http-api (paths under /v1) before Cloudflare blocks it
    for 10 s. Claude.ai connector traffic for the whole family can arrive from the same
    few Anthropic egress IPs, so keep this well above a busy tool-calling session. See
    issue #35. (Don't write slash-star here: tfvars_to_hcp.py reads it as a comment.)
  EOT
  type        = number
  default     = 50

  validation {
    condition     = var.edge_rate_limit_requests_per_10s >= 10
    error_message = "Set at least 10, or MCP sessions will be blocked mid-conversation."
  }
}

# ---- Access control -------------------------------------------------------

variable "enable_mcp_saas_oidc" {
  description = <<-EOT
    ADR-0005 (the decision): stand up a Cloudflare Access **SaaS** application (OIDC
    protocol) to act as the MCP server's OIDC issuer. This is the recommended per-user
    auth path — CF Access is the IdP (per-app issuer under the team domain), the
    family allowlist lives in ONE place (the CF Access policy, not duplicated into
    AUTH_BUDGET_ACL), JWKS is same-origin, and access/refresh token lifetimes are
    configurable to "stop re-auth prompts."

    This is a SaaS (OIDC) app, NOT the self-hosted app that failed in ADR-0003. It leaves the MCP origin's proxied DNS record untouched — auth
    happens out of band at the CF SaaS endpoints via the OAuth 2.1 PKCE flow.

    Defaults OFF: enabling it creates the SaaS app + client credentials. Turn on at
    cutover (docs/mcp-budget-server.md §7), after which you copy the client ID/secret
    into mcp.env and flip AUTH_PROVIDER=oidc. Requires var.mcp_oauth_redirect_uris.
  EOT
  type        = bool
  default     = false
}

variable "cloudflare_team_domain" {
  description = <<-EOT
    Your Cloudflare Zero Trust team domain, e.g. "myteam.cloudflareaccess.com" (Zero Trust
    → Settings → Custom Pages). Only used to print the exact MCP OIDC issuer in the
    mcp_saas_oidc_issuer output — provider v4 does not expose it. Optional.
  EOT
  type        = string
  default     = ""
}

variable "mcp_oauth_redirect_uris" {
  description = <<-EOT
    OAuth redirect/callback URIs registered on the MCP SaaS-OIDC app (ADR-0005), one per
    AI client that connects (Claude.ai, Desktop, Code). Only used when
    var.enable_mcp_saas_oidc is true. Exact URIs vary by client version — start from the
    client's connector docs (e.g. https://claude.ai/api/mcp/auth_callback) and extend.
    CF puts the redirect URI in the access token's `aud`, so every URI here must ALSO be
    listed in the MCP server's OIDC_ACCEPTED_AUDIENCES (mcp.env).
  EOT
  type        = list(string)
  default     = []
}

variable "mcp_oidc_access_token_lifetime" {
  description = <<-EOT
    Access-token lifetime for the MCP SaaS-OIDC app (ADR-0005). Keep this SHORT — a
    long-lived access token on a write-capable financial endpoint enlarges the leak
    blast-radius. Durability comes from the refresh token, not a long access token.
    Format like "30m", "1h". Only used when var.enable_mcp_saas_oidc is true.
  EOT
  type        = string
  default     = "30m"
}

variable "mcp_oidc_refresh_token_lifetime" {
  description = <<-EOT
    Refresh-token lifetime for the MCP SaaS-OIDC app (ADR-0005). This is the durable,
    revocable credential that lets clients silently refresh without a new login prompt —
    the direct lever for "stop re-auth prompts." Format like "720h" (30 days). Only used
    when var.enable_mcp_saas_oidc is true.
  EOT
  type        = string
  default     = "720h"
}

variable "family_emails" {
  description = "Allowlisted Google account emails that may reach Actual via Cloudflare Access."
  type        = list(string)
}

variable "admin_ssh_public_key" {
  description = "Your SSH public key, for root login to the VPS."
  type        = string
}

variable "admin_ip_cidr" {
  description = "Your home/office IP in CIDR form (e.g. 203.0.113.4/32) — SSH is locked to this (when ssh_over_tailscale_only is false)."
  type        = string
}

variable "ssh_over_tailscale_only" {
  description = <<-EOT
    When true, DROP the public SSH (tcp/22) firewall rule entirely — admin SSH is then
    reachable ONLY over the Tailscale tailnet (docs/install-tailscale.md), and an inbound
    udp/41641 rule is added so Tailscale can form a direct connection instead of relaying.
    When false (default), the original rule stands: tcp/22 open from var.admin_ip_cidr.

    ⚠️ Flip to true ONLY AFTER you have installed Tailscale on the box and confirmed you can
    SSH in over its 100.x tailnet address (install-tailscale.md §4). Applying this before
    Tailscale works locks you out of the public SSH path. var.admin_ip_cidr is still required
    either way (it's the SSH source when this is false, and your break-glass if you flip back).
  EOT
  type        = bool
  default     = false
}

variable "restrict_origin_to_cloudflare" {
  description = <<-EOT
    When true (default), the firewall admits tcp/80 and tcp/443 ONLY from Cloudflare's
    published IP ranges (read live via the cloudflare_ip_ranges data source), so the origin
    can't be reached around Cloudflare Access by someone who knows its IP. See ADR-0007.
    When false, 80/443 are open to 0.0.0.0/0 and ::/0 again — break-glass only (e.g. the
    Cloudflare ranges API is down and you must apply some other change). Admin SSH is
    unaffected either way (see ssh_over_tailscale_only).
  EOT
  type        = bool
  default     = true
}

variable "google_idp_name" {
  description = <<-EOT
    Name of the Google login method exactly as it appears in
    Zero Trust > Settings > Authentication (install doc step 2a). Used to look up
    the IdP for Access auto-redirect. Default "Google"; override if you reused an
    existing IdP that's named differently.
  EOT
  type        = string
  default     = "Google"
}

variable "access_session_duration" {
  description = <<-EOT
    How long a Cloudflare Access browser session lasts before Google re-login is required.
    Longer = less frequent re-auth, which keeps the web/PWA sync channel flowing (Actual is
    local-first, so offline editing is never blocked — only sync needs a live Access cookie);
    shorter = smaller window if a device is lost. "730h" = 1 month, "24h" = daily.
    Valid values include 30m, 6h, 12h, 24h, 168h (1 week), 730h (1 month).
  EOT
  type        = string
  default     = "730h"
}

# ---- Compute sizing -------------------------------------------------------

variable "server_type" {
  description = <<-EOT
    Hetzner server type. cpx21 (3 vCPU / 4GB AMD) for US locations; the cx* Intel
    line (e.g. cx22) is EU-only, so it can't be used with location = ash/hil.
  EOT
  type        = string
  default     = "cpx21"
}

variable "location" {
  description = "Hetzner location. ash = Ashburn/US-East, hil = Hillsboro/US-West, nbg1/fsn1/hel1 = EU, sin = Singapore."
  type        = string
  default     = "ash"
}

variable "volume_size_gb" {
  description = "Persistent data volume size in GB (Actual data + Hub SQLite live here)."
  type        = number
  default     = 20
}
