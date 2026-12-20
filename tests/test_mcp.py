"""MCP integration against the fake stdio server fixture.

Real subprocess, real JSON-RPC pipes, fake tools. This proves the
client/provider/config/gating plumbing; it does not prove any real
third-party MCP server works -- that is a workstation check.
"""
import sys
from pathlib import Path

import pytest

from ai_apply.config import Config, McpServerConfig, load_config
from ai_apply.lib.tool_loop import run_tool_loop
from ai_apply.llm.base import LLMMessage
from ai_apply.output import Output
from ai_apply.plugins.base import RiskLevel
from ai_apply.tools import build_registry
from ai_apply.tools.mcp_client import McpError, McpStdioClient
from ai_apply.tools.mcp_provider import McpToolProvider

FAKE = Path(__file__).parent / "fixtures" / "fake_mcp_server.py"


def _server(**overrides):
    values = {"name": "fake", "command": [sys.executable, str(FAKE)]}
    values.update(overrides)
    return McpServerConfig(**values)


def _cfg(tmp_path, **overrides):
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.vaults, cfg.notes_dirs = [], []
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def test_client_initialize_list_paginate_call_close():
    client = McpStdioClient(_server())
    try:
        tools = client.list_tools()
        assert [t["name"] for t in tools] == ["echo", "add", "explode"]
        assert client.server_info["name"] == "fake-mcp"
        result = client.call_tool("add", {"a": 2, "b": 3})
        assert result["content"][0]["text"] == '{"sum": 5}'
        with pytest.raises(McpError, match="unknown tool"):
            client.call_tool("missing", {})
    finally:
        client.close()
    assert client._proc is None


def test_client_missing_command_is_plain_error():
    client = McpStdioClient(_server(command=["/nonexistent/mcp-server"]))
    with pytest.raises(McpError, match="failed to start"):
        client.list_tools()
    client.close()


def test_provider_namespacing_risk_and_call(tmp_path):
    provider = McpToolProvider(_server())
    cfg = _cfg(tmp_path)
    try:
        specs = {s.name: s for s in provider.list_tools(cfg)}
        assert set(specs) == {"mcp_fake__echo", "mcp_fake__add",
                              "mcp_fake__explode"}
        assert specs["mcp_fake__echo"].risk is RiskLevel.READ
        assert specs["mcp_fake__add"].risk is RiskLevel.MODIFY
        assert specs["mcp_fake__explode"].risk is RiskLevel.DESTRUCTIVE
        assert provider.call(cfg, "echo", {"text": "hi"}) == "hi"
        assert provider.call(cfg, "add", {"a": 1, "b": 2}) == {"sum": 3}
        with pytest.raises(McpError, match="kaboom"):
            provider.call(cfg, "explode", {})
    finally:
        provider.close()


def test_provider_disabled_and_permission_off(tmp_path):
    cfg = _cfg(tmp_path)
    assert McpToolProvider(_server(enabled=False)).list_tools(cfg) == []
    cfg.permissions["mcp_tools"] = False
    provider = McpToolProvider(_server())
    assert provider.list_tools(cfg) == []
    with pytest.raises(PermissionError):
        provider.call(cfg, "echo", {"text": "hi"})
    provider.close()


def test_config_parsing(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(
        '[tools]\nenabled = true\napproval = "always"\n\n'
        '[mcp.servers.files]\n'
        'command = "npx"\n'
        'args = ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]\n'
        'env = { TOKEN = "${MY_TOKEN}" }\n'
        'timeout_seconds = 45\n'
        'approval = "mutating"\n'
        'auto_approve_tools = ["read_file"]\n\n'
        '[mcp.servers.off]\ncommand = ["x"]\nenabled = false\n')
    cfg = load_config(config)
    assert cfg.tools_approval == "always"
    server = cfg.mcp_servers["files"]
    assert server.argv[:2] == ["npx", "-y"]
    assert server.timeout_seconds == 45
    assert server.auto_approve_tools == ["read_file"]
    assert cfg.mcp_servers["off"].enabled is False


def test_config_bad_approval_mode_fails_loudly(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[tools]\napproval = "sometimes"\n')
    with pytest.raises(ValueError, match="approval"):
        load_config(config)


def test_mcp_tool_through_agent_loop_gated(tmp_path):
    """End to end: model proposes mcp_fake__add, gate approves, the
    fake server executes, result returns to the model."""
    class Backend:
        supports_tools = True

        def __init__(self):
            self.replies = [
                LLMMessage(role="assistant", content="", tool_calls=[
                    {"function": {"name": "mcp_fake__add",
                                  "arguments": {"a": 20, "b": 22}}}]),
                LLMMessage(role="assistant", content="The sum is 42."),
            ]
            self.messages = []

        def chat_with_tools(self, messages, tools, model=None, **kw):
            self.messages.append(list(messages))
            return self.replies.pop(0)

    cfg = _cfg(tmp_path, mcp_servers={"fake": _server()})
    registry = build_registry(cfg)
    backend = Backend()
    try:
        result = run_tool_loop("add 20 and 22", [tmp_path], cfg, Output(),
                               backend, "m", registry,
                               input_fn=lambda _: "y")
    finally:
        registry.close()
    assert result.applied == 1 and result.summary == "The sum is 42."
    assert '"sum": 42' in backend.messages[1][-1].content


def test_broken_mcp_server_does_not_break_registry(tmp_path):
    cfg = _cfg(tmp_path, mcp_servers={
        "broken": _server(name="broken", command=["/nonexistent/x"])})
    registry = build_registry(cfg)
    try:
        names = {s.name for s in registry.specs(cfg)}
    finally:
        registry.close()
    assert "filesystem__search" in names  # built-ins survive
    assert any("mcp_broken" in e for e in registry.errors)
