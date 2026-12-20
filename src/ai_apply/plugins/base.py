"""Plugin contract and permission inheritance.

Every plugin declares name, version, risk level, the permissions it needs
and its tools (JSON-schema style). Effective permissions are the plugin's
required set intersected with the global config permissions; a plugin can
only restrict, unless the user sets an explicit per-plugin override in
``[plugins.<name>]`` in config.toml. Checks run before planning/execution.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..config import Config


class RiskLevel(str, Enum):
    READ = "read"
    MODIFY = "modify"
    DESTRUCTIVE = "destructive"
    SYSTEM = "system"


@dataclass
class ToolDef:
    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass
class Plugin:
    name: str
    version: str
    risk_level: RiskLevel
    permissions_required: list[str]
    tools: list[ToolDef] = field(default_factory=list)
    enabled_by_default: bool = True

    def effective_permissions(self, cfg: Config) -> set[str]:
        """Global permissions, restricted to what this plugin declares.
        An explicit user override in config replaces the intersection."""
        if override := cfg.plugin_overrides.get(self.name):
            return {p for p, allowed in override.items() if allowed}
        global_allowed = {p for p, allowed in cfg.permissions.items() if allowed}
        return set(self.permissions_required) & global_allowed

    def check_permission(self, cfg: Config, permission: str) -> None:
        if permission not in self.effective_permissions(cfg):
            raise PermissionError(
                f"plugin {self.name!r} lacks permission {permission!r}; "
                "enable it in config.toml [permissions] or [plugins.<name>]")

    def execute(self, tool_name: str, args: dict[str, Any],
                context: dict[str, Any]) -> Any:
        raise NotImplementedError(f"{self.name}: tool {tool_name!r} not implemented")


class PluginRegistry:
    """Name -> plugin map. The daemon (Slice 3) will share this registry."""

    def __init__(self) -> None:
        self._plugins: dict[str, Plugin] = {}

    def register(self, plugin: Plugin) -> None:
        self._plugins[plugin.name] = plugin

    def get(self, name: str) -> Plugin:
        if name not in self._plugins:
            raise KeyError(f"unknown plugin: {name!r}")
        return self._plugins[name]

    def names(self) -> list[str]:
        return sorted(self._plugins)

    def plugins(self) -> list[Plugin]:
        return [self._plugins[name] for name in self.names()]

    def tools_for(self, cfg: Config) -> list[ToolDef]:
        out: list[ToolDef] = []
        for plugin in self._plugins.values():
            if plugin.effective_permissions(cfg):
                out.extend(plugin.tools)
        return out
