# Runbook: Terraform via HCP Terraform

**Workspace:** `kstimpert-org` / project `household-os` / workspace `household-os` (app.terraform.io)
**Code:** `infra/terraform/` · **State, variables and runs:** in HCP
**Gate:** a plan on every PR; every apply is confirmed by a human in HCP (auto-apply is off)

Why: [ADR-0011](decisions/0011-terraform-hcp-vcs-runs.md). Application deploys are a separate
pipeline: [`runbook-deploy.md`](runbook-deploy.md).

---

## 1 — One-time migration (from Local execution)

Do this on the machine that has `infra/terraform/terraform.tfvars` and a working
`terraform login`. Nothing changes in your infrastructure: this moves *where* runs happen
and where variable values live.

### 1a. Copy the variables into HCP

Dry run first. It lists each variable and whether it'll be created or updated, never the values:

**bash (macOS/Linux):**
```bash
python3 infra/terraform/scripts/tfvars_to_hcp.py
python3 infra/terraform/scripts/tfvars_to_hcp.py --apply --configure-workspace
```

**PowerShell 7 (Windows):**
```powershell
python infra\terraform\scripts\tfvars_to_hcp.py
python infra\terraform\scripts\tfvars_to_hcp.py --apply --configure-workspace
```

`--configure-workspace` sets these on the workspace:
- **Execution mode:** Remote
- **Working directory:** `infra/terraform`
- **VCS triggers:** always trigger runs (every push, not only `infra/terraform/` changes).
  The HCP check is required on every PR, so a path filter would leave PRs that don't touch
  Terraform waiting on a check that never reports. A plan with no changes finishes on its own.
- **Auto-apply:** off
- **Speculative plans on PRs:** on

In the HCP UI, open the workspace ▸ **Variables** and check the list. `hcloud_token` and
`cloudflare_api_token` should show as **Sensitive**. Under **Settings ▸ General**, set the
Terraform version to the one you've been using locally (`terraform version`).

### 1b. Prove HCP produces the same plan

```bash
cd infra/terraform
mv terraform.tfvars ../terraform.tfvars.bak     # PowerShell: Move-Item terraform.tfvars ..\terraform.tfvars.bak
terraform init
terraform plan
```

This plan now runs in HCP using the workspace variables. It must say **No changes**. If it
wants to change anything, a variable didn't come across as intended: compare it against
`../terraform.tfvars.bak`, fix the variable in HCP, and plan again.

### 1c. Connect the repository

Workspace ▸ **Settings ▸ Version Control** ▸ **Connect to version control** ▸ GitHub (install
the HCP Terraform GitHub App on `kstimp/household-os` when asked) ▸ select the repo:
- **VCS branch:** `main`
- **Automatic speculative plans:** on
- Leave the working directory and VCS triggers as 1a set them.

Then, in GitHub's branch protection for `main` (`runbook-deploy.md` §1c), add the HCP check
(`Terraform Cloud/kstimpert-org/household-os`) as required. That name needs the org's
**Settings ▸ Version Control ▸ Aggregated commit status** turned **off**. With it on, the check
is named `Terraform Cloud/kstimpert-org/repo-id-…` and the required one never reports. The check
shows up after the first PR is opened.

### 1d. Retire the local tfvars

Once a PR plan and a confirmed apply have both worked (§2), delete `../terraform.tfvars.bak`,
or keep it somewhere outside the repo as an offline backup of the tokens.

---

## 2 — Changing infrastructure (code change)

1. Branch, edit `infra/terraform/`, open a PR.
2. The PR gets an **HCP Terraform** check. Click **Details** to read the plan. CI's
   `Terraform fmt + validate` runs alongside it.
3. Merge when the plan is what you meant.
4. HCP starts a run on `main`. When it reaches **Needs confirmation**, open it (HCP ▸
   workspace ▸ **Runs**, or the link on the merge commit's check), re-read the plan, then
   **Confirm & apply**.

While you're editing, `terraform plan` from `infra/terraform/` gives you the same remote plan
without opening a PR. `terraform apply` from the CLI is refused: applies only happen through
step 4.

## 3 — Changing a variable (no code change)

For example: a new family email, rotating a token, or the `admin_ip_cidr` break-glass.

1. HCP ▸ workspace ▸ **Variables** ▸ edit the value. Sensitive values can be replaced but not
   read back.
2. **Actions ▸ Start new run** ▸ *Plan and apply* ▸ **Start run**.
3. Review the plan, then **Confirm & apply**.

## 4 — Reading outputs

`terraform output` works from `infra/terraform/` as before, reading state from HCP. That
includes `-raw` for the origin certs and keys the install guides export.

## 5 — Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Apply not allowed for workspaces with a VCS connection` | CLI apply on a VCS-driven workspace | Expected: use §2 or §3. |
| Plan wants to change resources right after migrating | A variable differs from your old tfvars (often a list or number typed differently) | Compare against `terraform.tfvars.bak`, fix it in HCP, re-plan (§1b). |
| `No value for required variable` in an HCP run | The variable isn't in the workspace | Add it under **Variables** (or re-run the script), then re-plan. |
| PR shows no HCP check | The PR doesn't touch `infra/terraform/`, or the VCS connection or speculative plans setting is off | Check §1c. |
| Required `Terraform Cloud/…/household-os` check stuck on "Expected — waiting for status" | Aggregated commit status is on (the status is named `…/repo-id-…`), or it was on when the PR's plan ran | Turn it off (§1c). Statuses already posted aren't renamed, so push a new commit touching `infra/terraform/` to get a fresh plan. |
| `failed to create ruleset "http_ratelimit"` (or `"http_request_firewall_custom"`): a similar configuration with rules already exists | The zone already has rate-limit or custom WAF rules added by hand in the dashboard. A zone holds one ruleset per phase. | Cloudflare ▸ zone ▸ **Security ▸ WAF**: delete the hand-made rules on the **Rate limiting rules** or **Custom rules** tab (Terraform now manages both), then re-run the apply (§3). |
| `Authentication error` / 403 on `cloudflare_ruleset` | The API token lacks **Zone ▸ Zone WAF ▸ Edit** | Add it to the token (`install-actual.md` §4b); the token value doesn't change, so nothing to update in HCP. Re-run (§3). |
| `Authentication error` / 403 on `cloudflare_zone_settings_override` | The API token lacks **Zone ▸ Zone Settings ▸ Edit** (issue #34) | Add it to the token (`install-actual.md` §4b); the token value doesn't change, so nothing to update in HCP. Re-run (§3). |
| Plan shows a change to `cloudflare_zone_settings_override.tls` you didn't make | Someone changed SSL/TLS or HSTS settings in the dashboard | Apply it to put Terraform's values back. To change a setting for real, edit `main.tf`. |
| `terraform destroy` reverted SSL mode, HSTS, etc. | Expected: on destroy, `cloudflare_zone_settings_override` restores the values the zone had before Terraform first applied it | Nothing, unless you're keeping the zone: then set Full (strict) by hand in the dashboard. |
| An MCP client or REST client gets `429` / error 1015 | It went over the edge rate limit (issue #35) | Raise `edge_rate_limit_requests_per_10s` in HCP and run §3. |
| Locked out after an apply (SSH or origin) | A firewall change | Hetzner web console (`install-tailscale.md` §7), or set `admin_ip_cidr`/`ssh_over_tailscale_only` in HCP and run §3. |
