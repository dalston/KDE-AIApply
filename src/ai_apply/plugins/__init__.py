"""Plugins. Built: filesystem, knowledge_notes, plasma_clipboard,
getent, doc_exporter. No plugin stubs remain (see ROADMAP.md)."""
from .base import Plugin, PluginRegistry, RiskLevel, ToolDef
from .doc_exporter import DocExporterPlugin
from .filesystem import FilesystemPlugin
from .getent import GetentPlugin
from .knowledge_notes import KnowledgeNotesPlugin
from .plasma_clipboard import ClipboardUnavailable, PlasmaClipboardPlugin

__all__ = [
    "ClipboardUnavailable",
    "DocExporterPlugin",
    "FilesystemPlugin",
    "GetentPlugin",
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
    registry.register(GetentPlugin())
    registry.register(DocExporterPlugin())
    return registry
