"""Switchable AI endpoints (Dec 31, 2026): local / z2 standby /
custom Ollama + OpenAI-compatible, provider registry, privacy and
network gates. Fake HTTP only -- no live Z2 or vendor calls."""
import io
import json
import urllib.request

import pytest

from ai_apply.agent import _private_context_allowed
from ai_apply.config import load_config
from ai_apply.llm.base import BackendNotConfigured, LLMMessage
from ai_apply.llm.providers import (
    endpoint_provider_types,
    register_endpoint_provider,
)
from ai_apply.llm.stubs import load_backend
from ai_apply.router import route


def _write(tmp_path, text):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(text)
    return load_config(cfg_file)


def test_presets_local_active_z2_standby(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.endpoint_name == "local"
    assert cfg.backend == "ollama_local"
    z2 = cfg.endpoints["z2"]
    assert z2.base_url == "http://100.79.108.89:11435"
    assert z2.model == "gpt-oss:20b"
    assert z2.enabled is False  # standby: never default/fallback


def test_switch_local_z2_local_restores_exactly(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    cfg.select_endpoint("z2")
    assert (cfg.backend, cfg.base_url, cfg.model) == (
        "z2", "http://100.79.108.89:11435", "gpt-oss:20b")
    cfg.select_endpoint("local")
    assert (cfg.backend, cfg.base_url, cfg.model) == (
        "ollama_local", "http://localhost:11434", "qwen2.5:7b")
    with pytest.raises(ValueError, match="unknown endpoint"):
        cfg.select_endpoint("nope")


def test_custom_endpoints_from_config(tmp_path):
    cfg = _write(tmp_path, """
[llm]
default_endpoint = "gateway"
[permissions]
network_llm = true
[llm.endpoints.gateway]
type = "openai"
base_url = "https://llm.example.com/v1"
model = "some-model"
api_key_env = "GATEWAY_KEY"
[llm.endpoints.bigbox]
type = "ollama"
base_url = "http://192.168.1.50:11434"
model = "llama3:70b"
timeout_seconds = 300
""")
    assert cfg.endpoint_name == "gateway"
    assert cfg.model == "some-model"
    cfg.select_endpoint("bigbox")
    assert cfg.timeout_seconds == 300
    assert load_backend("gateway", cfg).name == "gateway"
    assert load_backend("bigbox", cfg).base_url == \
        "http://192.168.1.50:11434"


def test_legacy_config_unchanged_and_legacy_tables(tmp_path):
    # Old config, stub disabled: exact old behaviour.
    cfg = _write(tmp_path, """
[llm]
default_backend = "ollama_local"
default_model = "qwen2.5:7b"
base_url = "http://localhost:11434"
[llm.openai]
enabled = false
""")
    assert cfg.endpoint_name == "local"
    assert "openai" not in cfg.endpoints
    with pytest.raises(BackendNotConfigured):
        load_backend("openai", cfg).generate("hi")
    # Enabling the legacy table makes it a real endpoint.
    cfg = _write(tmp_path, """
[permissions]
network_llm = true
[llm.openai]
enabled = true
model = "gpt-x"
""")
    backend = load_backend("openai", cfg)
    assert backend.base_url == "https://api.openai.com/v1"


def test_remote_endpoint_needs_network_llm(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert not cfg.has_permission("network_llm")
    with pytest.raises(BackendNotConfigured, match="network_llm"):
        load_backend("z2", cfg)
    cfg.permissions["network_llm"] = True
    assert load_backend("z2", cfg).name == "z2"  # standby, explicit


def test_router_never_auto_routes_to_standby_or_remote(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    cfg.specialist_backend = "z2"  # standby + remote, network off
    r = route("design a system architecture, deep analysis", cfg)
    assert r.backend == "ollama_local"
    cfg.permissions["network_llm"] = True
    cfg.endpoints["z2"].enabled = True
    r = route("design a system architecture, deep analysis", cfg)
    assert (r.backend, r.model) == ("z2", "gpt-oss:20b")
    # Explicit override always wins, standby included.
    r = route("list files", cfg, backend_override="z2")
    assert r.backend == "z2"


def test_router_routine_uses_selected_default(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    cfg.select_endpoint("z2")
    r = route("list all log files", cfg)
    assert (r.backend, r.model) == ("z2", "gpt-oss:20b")


def test_private_context_loopback_ollama_only(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert _private_context_allowed(cfg, "local") is True
    assert _private_context_allowed(cfg, "ollama_local") is True
    assert _private_context_allowed(cfg, "z2") is False
    assert _private_context_allowed(cfg, "openai") is False


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_http(monkeypatch, handler):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return _Resp(handler(req).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return seen


def test_openai_compat_generate_stream_tools_models(tmp_path,
                                                    monkeypatch):
    monkeypatch.setenv("GATEWAY_KEY", "sekret-value")
    cfg = _write(tmp_path, """
[permissions]
network_llm = true
[llm.endpoints.gateway]
type = "openai"
base_url = "https://llm.example.com"
model = "m1"
api_key_env = "GATEWAY_KEY"
""")
    backend = load_backend("gateway", cfg)
    assert backend.base_url == "https://llm.example.com/v1"

    def handler(req):
        if req.full_url.endswith("/models"):
            return json.dumps({"data": [{"id": "m1"}, {"id": "m2"}]})
        payload = json.loads(req.data.decode())
        assert req.headers["Authorization"] == "Bearer sekret-value"
        if payload.get("stream"):
            return ('data: {"choices":[{"delta":{"content":"he"}}]}\n'
                    'data: {"choices":[{"delta":{"content":"llo"}}]}\n'
                    "data: [DONE]\n")
        if payload.get("tools"):
            return json.dumps({"choices": [{"message": {
                "content": "", "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "filesystem__read",
                                 "arguments": "{\"path\": \"x\"}"}}]}}]})
        return json.dumps({"choices": [{"message": {
            "content": "answer"}}]})

    seen = _fake_http(monkeypatch, handler)
    assert backend.generate("hi") == "answer"
    assert "".join(backend.stream("hi")) == "hello"
    reply = backend.chat_with_tools(
        [LLMMessage(role="user", content="read x")],
        [{"type": "function", "function": {"name": "filesystem__read"}}])
    assert reply.tool_calls[0]["function"]["name"] == "filesystem__read"
    assert [m.name for m in backend.list_models()] == ["m1", "m2"]
    assert all("sekret-value" not in req.full_url for req in seen)


def test_ollama_endpoint_health_is_api_tags(tmp_path, monkeypatch):
    cfg = load_config(tmp_path / "missing.toml")
    cfg.permissions["network_llm"] = True
    backend = load_backend("z2", cfg)
    seen = _fake_http(monkeypatch, lambda req: json.dumps(
        {"models": [{"name": "gpt-oss:20b"}, {"name": "gpt-oss:120b"}]}))
    assert [m.name for m in backend.list_models()] == [
        "gpt-oss:20b", "gpt-oss:120b"]
    assert seen[0].full_url == "http://100.79.108.89:11435/api/tags"


def test_endpoint_provider_registry_plugin_type(tmp_path):
    """A plugin registers a new endpoint type; core needs no change."""
    made = {}

    class FakeBackend:
        name = "fake"
        supports_tools = False

        def generate(self, prompt, model=None, **kw):
            return f"fake:{prompt}"

    def factory(cfg, endpoint):
        made["endpoint"] = endpoint
        return FakeBackend()

    register_endpoint_provider("fakeprov", factory)
    assert "fakeprov" in endpoint_provider_types()
    cfg = _write(tmp_path, """
[llm.endpoints.custom1]
type = "fakeprov"
base_url = "http://127.0.0.1:9999"
model = "fm"
""")
    backend = load_backend("custom1", cfg)
    assert backend.generate("hi") == "fake:hi"
    assert made["endpoint"].model == "fm"
    cfg2 = _write(tmp_path, """
[llm.endpoints.custom2]
type = "nosuchtype"
base_url = "http://127.0.0.1:9999"
""")
    with pytest.raises(ValueError, match="unknown endpoint type"):
        load_backend("custom2", cfg2)


def test_cli_endpoints_and_shell_switch(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from ai_apply.cli import main
    assert main(["endpoints"]) == 0
    out = capsys.readouterr().out
    assert "z2" in out and "standby" in out and "remote" in out
    assert "local" in out and "loopback" in out

    from ai_apply.output import Output
    from ai_apply.session_store import Session, SessionStore
    from ai_apply.shell import Shell
    cfg = load_config(tmp_path / "missing.toml")
    shell = Shell(cfg, Output(), Session(id="t"),
                  SessionStore(tmp_path), handlers={})
    shell.handle_line("/endpoint z2")
    assert cfg.endpoint_name == "z2"
    shell.handle_line("/endpoint local")
    assert cfg.endpoint_name == "local"
