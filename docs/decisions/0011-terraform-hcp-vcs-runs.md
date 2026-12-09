# 0011 — Terraform runs in HCP Terraform, driven by the repo (plan on PR, confirmed apply on merge)

- **Status:** Accepted (takes effect once the migration in `runbook-terraform.md` §1 is done)
- **Date:** 2026-12-09
- **Deciders:** Household OS owner
- **Related:** ADR-0010 (continuous deployment), `infra/terraform/versions.tf`,
  `infra/terraform/scripts/tfvars_to_hcp.py`, `docs/runbook-terraform.md`

## Context

State already lives in the HCP Terraform workspace `kstimpert-org/household-os`. Its
execution mode, though, was **Local**: plans and applies ran on the operator's laptop and read
a local `terraform.tfvars`. That was chosen so provider tokens never left the laptop. As a
result, Terraform was the one part of the system that ADR-0010's pipeline couldn't reach.
A PR changing `infra/terraform/` showed only `fmt`/`validate`, never what it would *do*, and
an infra change needed the laptop holding the tfvars file.

## Decision

Switch the workspace to **Remote execution, VCS-driven** from this repository:

- **Every PR that touches `infra/terraform/`** gets a speculative plan from HCP, shown as a
  status check on the PR with a link to the full plan. Review the plan before merging.
- **A merge to `main`** queues a run that plans, then **waits for a human to click "Confirm &
  apply"** in HCP. Auto-apply stays **off**. This keeps AGENTS.md's rule that nothing applies
  from an unreviewed plan, and a firewall or DNS mistake could lock out the admin.
- **Variable values move into HCP workspace variables.** The two provider tokens (and anything
  else declared `sensitive` in `variables.tf`) are marked **sensitive**, so they're write-only
  and masked in logs. `scripts/tfvars_to_hcp.py` copies them from the existing
  `terraform.tfvars` in one go.
- **Changing a variable without a code change** (for example the `admin_ip_cidr` break-glass, or
  `family_emails`) means editing the variable in HCP, then **New run**, then confirm.
- The CLI still works for `terraform plan` (a speculative remote plan, handy while editing) and
  for `terraform output`. HCP refuses `terraform apply` from the CLI on a VCS-connected
  workspace, so there's one path to production.
- `.terraformignore` keeps a stray local `terraform.tfvars` out of CLI-uploaded configurations.

## Where the keys live — alternatives considered

| Option | Verdict |
|---|---|
| **HCP workspace variables, sensitive** (chosen) | They sit next to the state that already holds the Origin cert private keys, so no new party is trusted. Write-only once saved. No secret in GitHub at all, because HCP's GitHub App reads the repo and posts the checks. |
| GitHub environment secrets + Actions running `terraform` (API-driven) | Needs an HCP API token *and* the provider tokens in GitHub, which puts more secrets in more places. The only gain is plan output as a PR comment instead of a check link. |
| HCP Vault Secrets / Vault Dedicated | HashiCorp has announced end-of-life for HCP Vault Secrets, and Vault Dedicated is a paid cluster to run. Workspace variables already give encrypted-at-rest, write-only storage for two tokens. |
| Keep Local execution (status quo) | No PR plans, laptop-bound applies, and nothing for the pipeline to automate. |
| Auto-apply on merge | Fully automatic, but one bad firewall rule locks out SSH and the origin. A single confirm click is cheap insurance. |

## Consequences

- **HCP now holds the provider tokens** as well as the state. Anyone with write access to the
  HCP workspace can run applies with them. Keep the HCP org to the owner, and enable 2FA.
  Rotating a token is an edit to the workspace variable.
- **Runs need HCP's GitHub App** installed on this repo, which has read access to code and
  write access to commit statuses.
- **Remote runs use HCP's free-tier concurrency** (one run at a time), which is plenty here.
- **The local `terraform.tfvars` is retired** once migrated. Delete it, or keep it outside the
  repo as an offline backup. It's still gitignored either way.
- The many runbook steps that said `terraform apply` now point at
  `runbook-terraform.md` §2 (code change) or §3 (variable change).
