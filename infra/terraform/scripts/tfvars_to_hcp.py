#!/usr/bin/env python3
"""Copy terraform.tfvars into the HCP Terraform workspace as workspace variables (ADR-0011).

Run once, on the machine that holds terraform.tfvars, when moving the workspace to
remote execution. Safe to re-run: existing variables are updated in place.

    python infra/terraform/scripts/tfvars_to_hcp.py              # dry run: lists what it would do
    python infra/terraform/scripts/tfvars_to_hcp.py --apply      # writes the variables
    python infra/terraform/scripts/tfvars_to_hcp.py --apply --configure-workspace

--configure-workspace also sets the workspace's execution mode to remote, its working
directory to infra/terraform, VCS triggers to "always trigger runs", and auto-apply off.
The VCS connection itself is made in the HCP UI (it needs the HCP GitHub App).

Values are sent as HCL exactly as written in the file. Variables declared `sensitive = true`
in variables.tf are stored as sensitive (write-only in HCP). Values are never printed.
Auth: the token `terraform login` saved, or TF_TOKEN_app_terraform_io. Standard library only.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # infra/terraform
API = "https://app.terraform.io/api/v2"


def read_text(path: Path) -> str:
    """Read a text file as UTF-8 whatever the OS locale (Windows defaults to cp1252).

    Also accepts a UTF-8 BOM or UTF-16, which PowerShell editors and redirects can produce.
    """
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")
HOSTNAME = "app.terraform.io"


def strip_comments(text: str) -> str:
    """Remove #, // and /* */ comments outside string literals."""
    out, i, n = [], 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
        elif c == '"':
            in_str = True
            out.append(c)
            i += 1
        elif c == "#" or text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse_tfvars(text: str) -> dict[str, str]:
    """Top-level `name = <HCL expression>` pairs, values as raw HCL text.

    Handles multi-line lists/maps and strings containing brackets. Heredocs are refused
    (none are used here; add support if that changes).
    """
    if "<<" in text:
        raise ValueError("heredoc values aren't supported; set that variable in the HCP UI")
    text = strip_comments(text)
    result: dict[str, str] = {}
    i, n = 0, len(text)
    name_re = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*")
    while True:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            return result
        m = name_re.match(text, i)
        if not m:
            raise ValueError(f"can't parse near: {text[i:i + 40]!r}")
        name, i = m.group(1), m.end()
        start, depth, in_str = i, 0, False
        while i < n:
            c = text[i]
            if in_str:
                if c == "\\":
                    i += 2
                    continue
                if c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c in "[{(":
                depth += 1
            elif c in "]})":
                depth -= 1
            elif c == "\n" and depth == 0:
                break
            i += 1
        value = text[start:i].strip()
        if not value or depth != 0 or in_str:
            raise ValueError(f"unterminated value for {name}")
        if name in result:
            raise ValueError(f"{name} is set twice")
        result[name] = value


def sensitive_vars(variables_tf: str) -> set[str]:
    """Names of variables declared with `sensitive = true`."""
    names = set()
    for m in re.finditer(r'variable\s+"([^"]+)"\s*\{(.*?)\n\}', strip_comments(variables_tf), re.S):
        if re.search(r"\bsensitive\s*=\s*true\b", m.group(2)):
            names.add(m.group(1))
    return names


def declared_vars(variables_tf: str) -> set[str]:
    return set(re.findall(r'variable\s+"([^"]+)"', strip_comments(variables_tf)))


def cloud_block(versions_tf: str) -> tuple[str, str]:
    org = re.search(r'organization\s*=\s*"([^"]+)"', versions_tf)
    ws = re.search(r'workspaces\s*\{[^}]*\bname\s*=\s*"([^"]+)"', versions_tf, re.S)
    if not (org and ws):
        raise ValueError("couldn't find organization / workspace name in versions.tf")
    return org.group(1), ws.group(1)


def token() -> str:
    tok = os.environ.get("TF_TOKEN_app_terraform_io")
    if tok:
        return tok
    creds = Path.home() / ".terraform.d" / "credentials.tfrc.json"
    if os.name == "nt":
        creds = Path(os.environ.get("APPDATA", "")) / "terraform.d" / "credentials.tfrc.json"
    try:
        return json.loads(read_text(creds))["credentials"][HOSTNAME]["token"]
    except (OSError, KeyError, ValueError):
        sys.exit(f"No HCP token: run `terraform login` (looked in {creds}) "
                 "or set TF_TOKEN_app_terraform_io.")


class Hcp:
    def __init__(self, tok: str):
        self.headers = {"Authorization": f"Bearer {tok}",
                        "Content-Type": "application/vnd.api+json"}

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            sys.exit(f"HCP API {method} {path}: {exc.code} {detail}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tfvars", default=str(HERE / "terraform.tfvars"))
    ap.add_argument("--apply", action="store_true", help="write to HCP (default: dry run)")
    ap.add_argument("--configure-workspace", action="store_true",
                    help="also set remote execution, working dir, always-trigger runs, manual apply")
    args = ap.parse_args()

    variables_tf = read_text(HERE / "variables.tf")
    values = parse_tfvars(read_text(Path(args.tfvars)))
    unknown = set(values) - declared_vars(variables_tf)
    if unknown:
        sys.exit(f"{args.tfvars} sets undeclared variables: {sorted(unknown)}")
    secret = sensitive_vars(variables_tf)
    org, ws_name = cloud_block(read_text(HERE / "versions.tf"))

    hcp = Hcp(token())
    ws = hcp.call("GET", f"/organizations/{org}/workspaces/{ws_name}")["data"]
    existing = {v["attributes"]["key"]: v for v in
                hcp.call("GET", f"/workspaces/{ws['id']}/vars")["data"]
                if v["attributes"]["category"] == "terraform"}

    print(f"Workspace {org}/{ws_name} ({ws['id']}), "
          f"execution mode: {ws['attributes'].get('execution-mode')}")
    for name in sorted(values):
        action = "update" if name in existing else "create"
        flag = " (sensitive)" if name in secret else ""
        print(f"  {action:6} {name}{flag}")
        if not args.apply:
            continue
        attrs = {"key": name, "value": values[name], "category": "terraform",
                 "hcl": True, "sensitive": name in secret}
        if name in existing:
            hcp.call("PATCH", f"/workspaces/{ws['id']}/vars/{existing[name]['id']}",
                     {"data": {"type": "vars", "id": existing[name]["id"], "attributes": attrs}})
        else:
            hcp.call("POST", f"/workspaces/{ws['id']}/vars", {"data": {"type": "vars", "attributes": attrs}})
    stale = sorted(set(existing) - set(values))
    if stale:
        print(f"  (left alone: in HCP but not in tfvars: {', '.join(stale)})")

    if args.configure_workspace:
        settings = {"execution-mode": "remote", "working-directory": "infra/terraform",
                    # Every PR needs the required HCP check, so plan on every push, not
                    # only infra/terraform/ changes (a no-change plan finishes on its own).
                    "file-triggers-enabled": False,
                    "auto-apply": False, "speculative-enabled": True}
        print("  workspace settings: " + ", ".join(f"{k}={v}" for k, v in settings.items()))
        if args.apply:
            hcp.call("PATCH", f"/workspaces/{ws['id']}",
                     {"data": {"type": "workspaces", "attributes": settings}})

    print("Done." if args.apply else "Dry run: nothing written. Re-run with --apply.")


if __name__ == "__main__":
    main()
