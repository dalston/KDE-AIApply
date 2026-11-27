"""knowledge_notes plugin -- PLANNED (Slice 3). Not implemented in Slice 1+2.

Will search Obsidian vaults (``.obsidian``, frontmatter, tags, headings,
wikilinks) and plain Markdown/ASCII note dirs, and inject concise,
token-budgeted guidance into agent context, citing note filenames.
Default vaults: ~/Documents/notes/Artham, ~/Documents/notes (configurable).
"""
from __future__ import annotations

from .base import Plugin, RiskLevel

PLANNED = ("Slice 3: knowledge_notes plugin is planned, not built yet "
           "(see ROADMAP.md)")


class KnowledgeNotesPlugin(Plugin):
    def __init__(self) -> None:
        super().__init__(name="knowledge_notes", version="0.1.0",
                         risk_level=RiskLevel.READ,
                         permissions_required=["notes_read"],
                         enabled_by_default=False)

    def execute(self, tool_name: str, args: dict, context: dict):
        raise NotImplementedError(PLANNED)
