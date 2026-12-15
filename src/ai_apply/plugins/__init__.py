"""Plugins. Built: filesystem, knowledge_notes, plasma_clipboard.
Stubs: getent, doc_exporter (planned, see ROADMAP.md)."""
from .base import Plugin, PluginRegistry, RiskLevel, ToolDef
from .filesystem import FilesystemPlugin
from .knowledge_notes import KnowledgeNotesPlugin
from .plasma_clipboard import ClipboardUnavailable, PlasmaClipboardPlugin

__all__ = [
    "ClipboardUnavailable",
    "FilesystemPlugin",
    "KnowledgeNotesPlugin",
    "PlasmaClipboardPlugin",
    "Plugin",
    "PluginRegistry",
    "RiskLevel",
    "ToolDef",
]


def default_registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(FilesystemPlugin())
    registry.register(KnowledgeNotesPlugin())
    registry.register(PlasmaClipboardPlugin())
    return registry
