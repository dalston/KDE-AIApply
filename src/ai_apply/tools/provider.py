"""ToolProvider: the one plugin interface for model-callable tools.

Built-in plugins and MCP servers both sit behind this contract, so the
agent loop, approval gate, and Ollama tool schema never care where a
tool came from. Adding a provider is one small module:

    class MyProvider(ToolProvider):
        name = "mine"
        def list_tools(self, cfg): return [ToolSpec(...)]
        def call(self, cfg, tool, args): ...

Namespacing: every tool the model sees is ``<provider>__<tool>``
(sanitised to ``[A-Za-z0-9_]``), so two providers can both offer
``search`` without colliding. ``ToolSpec.local_name`` is the name the
provider itself knows.

Privacy: a spec with ``private_context=True`` returns data that must
not leave the workstation (vault excerpts, clipboard). The registry
hides those tools entirely when the model endpoint is not loopback --
see ``lib/endpoint.py``. Hiding beats gating: the model cannot call
what it cannot see.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..config import Config
from ..lib.endpoint import is_loopback_url
from ..plugins.base import Plugin, RiskLevel

_UNSAFE = re.compile(r"[^A-Za-z0-9_]")
_TYPE_MAP = {"str": "string", "string": "string", "int": "integer",
             "integer": "integer", "float": "number", "number": "number",
             "bool": "boolean", "boolean": "boolean", "list": "array",
             "dict": "object", "object": "object", "array": "array"}


def qualify(provider: str, tool: str) -> str:
    return f"{_UNSAFE.sub('_', provider)}__{_UNSAFE.sub('_', tool)}"


@dataclass
class ToolSpec:
    provider: str
    local_name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)  # JSON Schema
    risk: RiskLevel = RiskLevel.MODIFY
    private_context: bool = False
    approval: str = ""  # provider/server override; "" = inherit config
    auto_approve: bool = False   # named in config auto_approve_tools
    always_approve: bool = False  # named in config always_approve_tools
    destructive_arg: str = ""  # arg scanned for destructive ops (shell)

    @property
    def name(self) -> str:
        """Qualified name the model calls."""
        return qualify(self.provider, self.local_name)

    def ollama_tool(self) -> dict[str, Any]:
        """Ollama /api/chat tool shape (OpenAI-compatible function)."""
        params = self.parameters or {"type": "object", "properties": {}}
        if params.get("type") != "object":
            params = {"type": "object", "properties": {}}
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": params}}

    def needs_approval(self, cfg: Config) -> bool:
        """Gate decision for one call. Explicit per-tool config wins,
        then the provider/server mode, then [tools] approval."""
        if self.always_approve:
            return True
        if self.auto_approve:
            return False
        mode = self.approval or cfg.tools_approval
        if mode == "always":
            return True
        if mode == "never":
            return False
        return self.risk is not RiskLevel.READ  # "mutating"


class ToolProvider(ABC):
    """One source of tools. ``list_tools`` may be lazy/expensive
    (MCP discovery); the registry calls it once per run and caches."""

    name: str = "provider"

    @abstractmethod
    def list_tools(self, cfg: Config) -> list[ToolSpec]:
        ...

    @abstractmethod
    def call(self, cfg: Config, tool: str, args: dict[str, Any]) -> Any:
        """Execute ``tool`` (local name) with model-supplied args.
        Raise on failure; the loop reports the error to the model."""
        ...

    def close(self) -> None:
        """Release processes/connections. Default: nothing to do."""


def _schema(shorthand: dict[str, Any]) -> dict[str, Any]:
    """Plugin ToolDef shorthand {"pattern": "str"} -> JSON Schema.
    A value that is already a schema dict passes through."""
    if shorthand.get("type") == "object" and "properties" in shorthand:
        return shorthand
    props = {}
    for key, value in shorthand.items():
        props[key] = value if isinstance(value, dict) else {
            "type": _TYPE_MAP.get(str(value).lower(), "string")}
    return {"type": "object", "properties": props}


# Per-tool risk where the plugin-wide level would over/under-gate.
_TOOL_RISK: dict[tuple[str, str], RiskLevel] = {
    ("filesystem", "search"): RiskLevel.READ,
    ("filesystem", "read"): RiskLevel.READ,
    ("filesystem", "list"): RiskLevel.READ,
    ("filesystem", "patch"): RiskLevel.MODIFY,
    ("filesystem", "trash"): RiskLevel.DESTRUCTIVE,
    ("plasma_clipboard", "get"): RiskLevel.READ,
    ("plasma_clipboard", "status"): RiskLevel.READ,
    ("plasma_clipboard", "set"): RiskLevel.MODIFY,
    ("doc_exporter", "formats"): RiskLevel.READ,
    ("doc_exporter", "export"): RiskLevel.MODIFY,
}
# Tools whose *results* are private context (see module docstring).
_PRIVATE_TOOLS = {("plasma_clipboard", "get")}


class BuiltinPluginProvider(ToolProvider):
    """Adapter: an existing ``Plugin`` as a ToolProvider. Permission
    checks stay inside the plugin's own execute()/methods."""

    def __init__(self, plugin: Plugin):
        self.plugin = plugin
        self.name = plugin.name

    def list_tools(self, cfg: Config) -> list[ToolSpec]:
        if not self.plugin.effective_permissions(cfg):
            return []
        return [ToolSpec(
            provider=self.name, local_name=t.name,
            description=t.description, parameters=_schema(t.parameters),
            risk=_TOOL_RISK.get((self.name, t.name), self.plugin.risk_level),
            private_context=(self.plugin.risk_level is RiskLevel.READ
                             and self.name == "knowledge_notes")
            or (self.name, t.name) in _PRIVATE_TOOLS)
            for t in self.plugin.tools]

    def call(self, cfg: Config, tool: str, args: dict[str, Any]) -> Any:
        return self.plugin.execute(tool, args, {"config": cfg})


class ToolRegistry:
    """All providers for one run. Specs are discovered once, cached,
    and filtered for endpoint privacy before the model sees them."""

    def __init__(self, providers: list[ToolProvider]):
        self._providers = {p.name: p for p in providers}
        self._specs: dict[str, ToolSpec] | None = None
        self.errors: list[str] = []  # provider discovery failures

    def specs(self, cfg: Config,
              allow_private: bool | None = None) -> list[ToolSpec]:
        if self._specs is None:
            self._specs = {}
            for provider in self._providers.values():
                try:
                    for spec in provider.list_tools(cfg):
                        self._specs[spec.name] = spec
                except Exception as exc:  # noqa: BLE001 -- not fatal
                    self.errors.append(f"{provider.name}: {exc}")
        specs = list(self._specs.values())
        if allow_private is None:
            ep = cfg.active_endpoint()
            allow_private = (ep is not None and ep.type == "ollama"
                             and is_loopback_url(ep.base_url))
        if not allow_private:
            specs = [s for s in specs if not s.private_context]
        return specs

    def ollama_tools(self, cfg: Config,
                     allow_private: bool | None = None) -> list[dict[str, Any]]:
        return [s.ollama_tool() for s in self.specs(cfg, allow_private)]

    def get(self, cfg: Config, qualified_name: str,
            allow_private: bool | None = None) -> ToolSpec | None:
        return {s.name: s for s in self.specs(cfg, allow_private)}.get(
            qualified_name)

    def call(self, cfg: Config, spec: ToolSpec,
             args: dict[str, Any]) -> Any:
        return self._providers[spec.provider].call(cfg, spec.local_name, args)

    def close(self) -> None:
        for provider in self._providers.values():
            try:
                provider.close()
            except Exception:  # noqa: BLE001, S110 -- close must not raise
                pass
