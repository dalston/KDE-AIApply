"""Model-callable tools: built-in plugins + MCP servers, one registry.

``build_registry(cfg)`` is the single construction point used by the
agent loop (and available to frontends/daemon). To add a provider:
write a ToolProvider subclass (see provider.py) and register it here,
or -- for an MCP server -- just add a ``[mcp.servers.<name>]`` table
to config.toml. Guides: docs/adding-a-tool-plugin.md,
docs/mcp-servers.md.
"""
from __future__ import annotations

from ..config import Config
from ..plugins import default_registry
from .mcp_client import McpError, McpStdioClient
from .mcp_provider import McpToolProvider
from .provider import (
    BuiltinPluginProvider,
    ToolProvider,
    ToolRegistry,
    ToolSpec,
)
from .shell_provider import ShellToolProvider

__all__ = [
    "BuiltinPluginProvider",
    "McpError",
    "McpStdioClient",
    "McpToolProvider",
    "ShellToolProvider",
    "ToolProvider",
    "ToolRegistry",
    "ToolSpec",
    "build_registry",
]


def build_registry(cfg: Config) -> ToolRegistry:
    providers: list[ToolProvider] = [
        BuiltinPluginProvider(plugin)
        for plugin in default_registry().plugins()]
    providers.append(ShellToolProvider())
    providers.extend(
        McpToolProvider(server) for server in cfg.mcp_servers.values()
        if server.enabled)
    return ToolRegistry(providers)
