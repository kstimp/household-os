terraform {
  required_version = ">= 1.6"

  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "~> 1.49"
    }
    cloudflare = {
      source = "cloudflare/cloudflare"
      # NOTE: Cloudflare provider resource names drift between majors.
      # This config targets v4.40+. If you bump to v5, several resources
      # are renamed (e.g. cloudflare_record -> cloudflare_dns_record,
      # cloudflare_zero_trust_access_* keep their names). Run
      # `terraform validate` after any provider upgrade.
      version = "~> 4.40"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }

  # State and runs live in HCP Terraform (ADR-0011).
  # - The workspace uses Remote execution and is connected to this repo (VCS-driven):
  #   a PR touching infra/terraform/ gets a speculative plan as a status check, and a
  #   merge to main queues an apply that a human confirms in HCP. Auto-apply is off.
  # - Variable values (tokens included, marked sensitive) are workspace variables in
  #   HCP, not a local terraform.tfvars. See docs/runbook-terraform.md.
  # - `terraform plan` from your machine still works (a speculative remote plan);
  #   `terraform apply` from the CLI is refused for a VCS-connected workspace.
  # - The PR check is "Terraform Cloud/<org>/<workspace>" only while the org's
  #   "aggregated commit status" setting is off; branch protection requires that name.
  cloud {
    organization = "kstimpert-org"
    workspaces {
      project = "household-os"
      name    = "household-os"
    }
  }
}

provider "hcloud" {
  token = var.hcloud_token
}

provider "cloudflare" {
  api_token = var.cloudflare_api_token
}
