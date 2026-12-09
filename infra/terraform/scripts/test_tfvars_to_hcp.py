"""Tests for tfvars_to_hcp.py's parsing (the API calls aren't exercised).

    python -m pytest infra/terraform/scripts
"""

import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tfvars_to_hcp", HERE / "tfvars_to_hcp.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_parses_scalars_lists_and_comments():
    text = '''
# a comment
hcloud_token = "abc#not-a-comment"   # trailing
domain       = "example.com"
ssh_over_tailscale_only = true
volume_size_gb = 10
family_emails = [
  "a@x.com", // one
  "b@x.com",   /* two */
]
mcp_oauth_redirect_uris = ["https://h/cb?a=[1]"]
'''
    v = mod.parse_tfvars(text)
    assert v["hcloud_token"] == '"abc#not-a-comment"'
    assert v["domain"] == '"example.com"'
    assert v["ssh_over_tailscale_only"] == "true"
    assert v["volume_size_gb"] == "10"
    assert v["family_emails"].replace(" ", "").replace("\n", "") == '["a@x.com","b@x.com",]'
    assert v["mcp_oauth_redirect_uris"] == '["https://h/cb?a=[1]"]'


def test_escaped_quote_in_string():
    assert mod.parse_tfvars('x = "say \\"hi\\" [" \n')["x"] == '"say \\"hi\\" ["'


@pytest.mark.parametrize("bad", ['x = [\n"a"\n', 'x = "open\n', 'x = <<EOF\nhi\nEOF\n',
                                 'x = 1\nx = 2\n', "= 1\n"])
def test_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        mod.parse_tfvars(bad)


def test_example_tfvars_matches_declared_variables():
    tf = HERE.parent
    values = mod.parse_tfvars(mod.read_text(tf / "terraform.tfvars.example"))
    declared = mod.declared_vars(mod.read_text(tf / "variables.tf"))
    assert set(values) <= declared


def test_sensitive_vars_from_variables_tf():
    sens = mod.sensitive_vars(mod.read_text(HERE.parent / "variables.tf"))
    assert {"hcloud_token", "cloudflare_api_token"} <= sens
    assert "domain" not in sens


def test_cloud_block():
    assert mod.cloud_block(mod.read_text(HERE.parent / "versions.tf")) == ("kstimpert-org", "household-os")


def test_api_flow_against_mock(tmp_path, monkeypatch):
    """Dry run writes nothing; --apply creates/updates with the right JSON:API bodies."""
    import json
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    calls = []

    class H(BaseHTTPRequestHandler):
        def _send(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append(("GET", self.path, None))
            if self.path.endswith("/vars"):
                self._send({"data": [{"id": "var-1", "attributes": {"key": "domain", "category": "terraform"}}]})
            else:
                self._send({"data": {"id": "ws-1", "attributes": {"execution-mode": "local"}}})

        def _write(self):
            n = int(self.headers["Content-Length"])
            calls.append((self.command, self.path, json.loads(self.rfile.read(n))))
            self._send({})

        do_POST = do_PATCH = _write

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(mod, "API", f"http://127.0.0.1:{srv.server_port}/api/v2")
    monkeypatch.setenv("TF_TOKEN_app_terraform_io", "t")
    tfvars = tmp_path / "t.tfvars"
    tfvars.write_text('hcloud_token = "secret"\ndomain = "example.org"\nfamily_emails = ["a@x"]\n')

    monkeypatch.setattr(sys, "argv", ["x", "--tfvars", str(tfvars)])
    mod.main()
    assert all(c[0] == "GET" for c in calls)

    calls.clear()
    monkeypatch.setattr(sys, "argv", ["x", "--tfvars", str(tfvars), "--apply", "--configure-workspace"])
    mod.main()
    srv.shutdown()
    writes = {(c[0], c[1]): c[2] for c in calls if c[0] != "GET"}
    tok = writes[("POST", "/api/v2/workspaces/ws-1/vars")]  # last POST wins in dict; check all below
    posts = [c[2]["data"]["attributes"] for c in calls if c[0] == "POST"]
    assert {p["key"]: p["sensitive"] for p in posts} == {"hcloud_token": True, "family_emails": False}
    assert all(p["hcl"] and p["category"] == "terraform" for p in posts)
    assert next(p for p in posts if p["key"] == "hcloud_token")["value"] == '"secret"'
    upd = writes[("PATCH", "/api/v2/workspaces/ws-1/vars/var-1")]["data"]
    assert upd["id"] == "var-1" and upd["attributes"]["value"] == '"example.org"'
    ws = writes[("PATCH", "/api/v2/workspaces/ws-1")]["data"]["attributes"]
    assert ws["execution-mode"] == "remote" and ws["auto-apply"] is False
    assert ws["file-triggers-enabled"] is False
    assert tok["data"]["type"] == "vars"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_read_text_is_locale_independent(tmp_path, encoding):
    # Windows' default codec is cp1252; files here are UTF-8 (variables.tf has emoji),
    # and PowerShell can write a BOM or UTF-16.
    p = tmp_path / "t.tfvars"
    p.write_bytes('domain = "example.org" # ⚠️ café\n'.encode(encoding))
    assert mod.read_text(p) == 'domain = "example.org" # ⚠️ café\n'
    assert mod.parse_tfvars(mod.read_text(p)) == {"domain": '"example.org"'}


def test_repo_files_decode_as_utf8():
    tf = HERE.parent
    text = mod.read_text(tf / "variables.tf")
    assert not text.isascii()  # the case that broke on Windows
    assert mod.sensitive_vars(text)
