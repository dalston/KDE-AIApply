"""Loopback privacy gate: names lie, the parsed host does not.

Regression for Dec 20, 2026: _notes_context gated on the backend
*name* "ollama_local", so pointing base_url at a Tailscale/LAN Ollama
sent vault excerpts off-workstation labelled "local only".
"""
import json

import pytest

from ai_apply.agent import _notes_context, _private_context_allowed, run_prompt
from ai_apply.config import Config
from ai_apply.lib.endpoint import endpoint_label, is_loopback_url
from ai_apply.output import Output
from ai_apply.session_store import Session


@pytest.mark.parametrize("url", [
    "http://localhost:11434",
    "http://localhost:11435/",
    "https://localhost",
    "http://127.0.0.1:11434",
    "http://127.0.0.2:11434",          # whole 127/8 is loopback
    "http://[::1]:11434",              # IPv6 loopback
    "http://app.localhost:11434",
])
def test_loopback_urls(url):
    assert is_loopback_url(url) is True
    assert endpoint_label(url) == "loopback"


@pytest.mark.parametrize("url", [
    "http://100.101.102.103:11435",    # Tailscale CGNAT
    "http://z2.tailnet.ts.net:11435",  # Tailscale MagicDNS
    "http://192.168.1.50:11434",       # LAN
    "http://10.0.0.5:11434",
    "https://api.openai.com",
    "http://example.com:11434",
    "http://[fd7a:115c:a1e0::1]:11434",  # Tailscale IPv6
    "localhost:11434",                 # no scheme: fail closed
    "not a url",
    "",
    None,
    "http://",
    "ftp://localhost:11434",           # wrong scheme: fail closed
])
def test_remote_or_unparseable_urls(url):
    assert is_loopback_url(url) is False
    assert endpoint_label(url) == "remote"


def _cfg_with_vault(tmp_path, base_url):
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    (vault / "Ansible.md").write_text("# Ansible\nUse handlers.\n")
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.vaults, cfg.notes_dirs = [vault], []
    cfg.base_url = base_url
    return cfg


def test_notes_context_remote_url_with_local_name_withheld(tmp_path):
    cfg = _cfg_with_vault(tmp_path, "http://z2.tailnet.ts.net:11435")
    assert _private_context_allowed(cfg, "ollama_local") is False
    assert _notes_context("ansible handlers", cfg, "ollama_local",
                          Output()) == ""


def test_notes_context_loopback_allowed(tmp_path):
    for url in ("http://127.0.0.1:11434", "http://[::1]:11434",
                "http://localhost:11434"):
        cfg = _cfg_with_vault(tmp_path, url)
        block = _notes_context("ansible handlers", cfg, "ollama_local",
                               Output())
        assert "[Ansible.md]" in block


def test_notes_context_unparseable_url_denied(tmp_path):
    cfg = _cfg_with_vault(tmp_path, "://nonsense")
    assert _notes_context("ansible", cfg, "ollama_local", Output()) == ""


def test_notes_context_remote_backend_never_qualifies(tmp_path):
    cfg = _cfg_with_vault(tmp_path, "http://127.0.0.1:11434")
    assert _private_context_allowed(cfg, "openai") is False
    assert _notes_context("ansible", cfg, "openai", Output()) == ""


class _FakeBackend:
    def __init__(self):
        self.prompts = []

    def generate(self, prompt, model=None, **kwargs):
        self.prompts.append(prompt)
        return json.dumps({"kind": "oneliner", "command": "true"})


def test_agent_prompt_to_remote_endpoint_has_no_vault_excerpts(tmp_path):
    cfg = _cfg_with_vault(tmp_path, "http://100.64.0.9:11435")
    fake = _FakeBackend()
    run_prompt("ansible handlers", [tmp_path], cfg, Output(),
               Session(id="t"), input_fn=lambda _: "y", backend=fake)
    assert "notes context" not in fake.prompts[0]
    assert "Use handlers" not in fake.prompts[0]
