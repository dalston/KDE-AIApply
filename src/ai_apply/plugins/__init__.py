"""Plugins. Slice 1+2: filesystem (full). Slice 3 stubs: getent,
knowledge_notes, plasma_clipboard, doc_exporter (planned, see ROADMAP.md)."""
from .base import Plugin, PluginRegistry, RiskLevel, ToolDef
from .filesystem import FilesystemPlugin

__all__ = ["Plugin", "PluginRegistry", "RiskLevel", "ToolDef", "FilesystemPlugin"]


def default_registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(FilesystemPlugin())
    return registry
