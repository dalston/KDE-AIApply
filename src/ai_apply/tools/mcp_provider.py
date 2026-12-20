"""An MCP server as a ToolProvider.

Discovery is lazy (first list_tools starts the server) and cached for
the run; the process is shut down by ToolRegistry.close() when the
agent loop finishes. A server that fails to start or list raises
McpError here and is reported by the registry -- the other providers
keep working.

Risk: MCP tools are other people's code with unknown side effects, so
the default is MODIFY (approval-gated). A server that annotates a tool
``readOnlyHint: true`` earns READ; ``destructiveHint: true`` is
DESTRUCTIVE. Per-server/per-tool approval config always wins over
hints (see ToolSpec.needs_approval).
"""
from __future__ import annotations

import json
from typing import Any

from ..config import Config, McpServerConfig
from ..plugins.base import RiskLevel
from .mcp_client import McpError, McpStdioClient
from .provider import ToolProvider, ToolSpec


def _risk(tool: dict[str, Any]) -> RiskLevel:
    annotations = tool.get("annotations") or {}
    if annotations.get("destructiveHint"):
        return RiskLevel.DESTRUCTIVE
    if annotations.get("readOnlyHint"):
        return RiskLevel.READ
    return RiskLevel.MODIFY


def _result_text(result: dict[str, Any]) -> Any:
    """MCP tools/call result -> plain value for the model.

    Text content blocks join; structuredContent passes through; an
    isError result raises so the loop feeds the failure back."""
    if result.get("isError"):
        text = _content_text(result) or "tool reported an error"
        raise McpError(text)
    if "structuredContent" in result:
        return result["structuredContent"]
    text = _content_text(result)
    if text:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    return result.get("content", [])


def _content_text(result: dict[str, Any]) -> str:
    parts = [str(block.get("text", ""))
             for block in result.get("content", []) or []
             if isinstance(block, dict) and block.get("type") == "text"]
    return "\n".join(p for p in parts if p)


class McpToolProvider(ToolProvider):
    def __init__(self, server: McpServerConfig,
                 client: McpStdioClient | None = None):
        self.server = server
        self.name = f"mcp_{server.name}"
        self._client = client or McpStdioClient(server)
        self._specs: list[ToolSpec] | None = None

    def list_tools(self, cfg: Config) -> list[ToolSpec]:
        if not self.server.enabled or not cfg.has_permission("mcp_tools"):
            return []
        if self._specs is None:
            self._specs = [self._spec(tool)
                           for tool in self._client.list_tools()]
        return self._specs

    def _spec(self, tool: dict[str, Any]) -> ToolSpec:
        local = str(tool.get("name", ""))
        return ToolSpec(
            provider=self.name, local_name=local,
            description=str(tool.get("description", "")),
            parameters=tool.get("inputSchema")
            or {"type": "object", "properties": {}},
            risk=_risk(tool), approval=self.server.approval,
            auto_approve=local in self.server.auto_approve_tools,
            always_approve=local in self.server.always_approve_tools)

    def call(self, cfg: Config, tool: str, args: dict[str, Any]) -> Any:
        if not cfg.has_permission("mcp_tools"):
            raise PermissionError(
                "permission 'mcp_tools' is disabled in config "
                "[permissions]; nothing executed")
        return _result_text(self._client.call_tool(tool, args))

    def close(self) -> None:
        self._client.close()
