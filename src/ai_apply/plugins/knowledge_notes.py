"""knowledge_notes plugin (Slice 3): Obsidian vaults + plain note dirs.

Read-only search over the configured vaults (``[notes] vaults``) and note
dirs (``[notes] notes_dirs``): Markdown/ASCII notes, YAML frontmatter
(title/tags/aliases), inline ``#tags``, headings and ``[[wikilinks]]``.
Missing roots are skipped silently; nested roots (a vault inside a notes
dir) are deduplicated so no note is counted twice. Hidden dirs such as
``.obsidian`` and ``.git`` are never entered. ``context()`` returns a
token-budgeted excerpt block citing note filenames, for agent context.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from ..config import Config
from .base import Plugin, RiskLevel, ToolDef

NOTE_EXTENSIONS = {".md", ".markdown", ".txt", ".text", ".org"}
_SKIP_DIRS = {".obsidian", ".git", ".trash", ".stfolder", "__pycache__"}
_TAG_RE = re.compile(r"(?<![\w/])#([A-Za-z][\w/-]*)")
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*\S)\s*$")


def _frontmatter(lines: list[str]) -> tuple[dict[str, Any], int]:
    """Minimal YAML frontmatter: scalar keys + inline/block lists only.

    Returns (fields, index of first body line). No YAML dependency; unknown
    or nested shapes are ignored rather than misparsed.
    """
    if not lines or lines[0].strip() != "---":
        return {}, 0
    fields: dict[str, Any] = {}
    list_key: str | None = None
    for i, line in enumerate(lines[1:], 1):
        if line.strip() in ("---", "..."):
            return fields, i + 1
        item = re.match(r"^\s*-\s+(.*\S)\s*$", line)
        if item and list_key:
            fields.setdefault(list_key, []).append(
                item.group(1).strip().strip("'\""))
            continue
        pair = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not pair:
            list_key = None
            continue
        key, value = pair.group(1).lower(), pair.group(2).strip()
        if value.startswith("[") and value.endswith("]"):
            fields[key] = [v.strip().strip("'\"")
                           for v in value[1:-1].split(",") if v.strip()]
            list_key = None
        elif value:
            fields[key] = value.strip("'\"")
            list_key = None
        else:
            fields[key] = []
            list_key = key
    return {}, 0  # unterminated frontmatter: treat whole file as body


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)] if value else []


class KnowledgeNotesPlugin(Plugin):
    def __init__(self) -> None:
        super().__init__(
            name="knowledge_notes", version="0.2.0", risk_level=RiskLevel.READ,
            permissions_required=["notes_read"],
            tools=[
                ToolDef("search", "Ranked search over vaults/notes",
                        {"query": "str", "limit": "int"}),
                ToolDef("read", "Read a note (paginated)",
                        {"path": "str", "start": "int", "count": "int"}),
                ToolDef("tags", "Tag counts across notes", {}),
                ToolDef("backlinks", "Notes linking to a title",
                        {"title": "str"}),
                ToolDef("context", "Budgeted excerpt block for a query",
                        {"query": "str", "max_chars": "int"}),
            ])

    # -- discovery ---------------------------------------------------------
    def roots(self, cfg: Config) -> list[Path]:
        seen: list[Path] = []
        for root in [*cfg.vaults, *cfg.notes_dirs]:
            real = Path(os.path.realpath(root.expanduser()))
            if real.is_dir() and real not in seen:
                seen.append(real)
        return seen

    def note_files(self, cfg: Config) -> list[Path]:
        self.check_permission(cfg, "notes_read")
        files: dict[str, Path] = {}
        for root in self.roots(cfg):
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames
                               if d not in _SKIP_DIRS and not d.startswith(".")]
                for name in filenames:
                    path = Path(dirpath) / name
                    if path.suffix.lower() in NOTE_EXTENSIONS:
                        files[os.path.realpath(path)] = path
        return sorted(files.values())

    def _parse(self, path: Path) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        lines = text.splitlines()
        fields, body_start = _frontmatter(lines)
        headings = [(i + 1, m.group(1)) for i, line in enumerate(lines)
                    if (m := _HEADING_RE.match(line))]
        title = (str(fields.get("title") or "")
                 or (headings[0][1] if headings else path.stem))
        tags = {t.lstrip("#").lower() for t in _as_list(fields.get("tags"))}
        tags |= {t.lower() for line in lines[body_start:]
                 for t in _TAG_RE.findall(line)}
        return {"path": str(path), "title": title, "lines": lines,
                "body_start": body_start, "headings": headings,
                "tags": sorted(tags),
                "aliases": _as_list(fields.get("aliases")),
                "links": _WIKILINK_RE.findall(text)}

    def _notes(self, cfg: Config) -> list[dict[str, Any]]:
        return [n for p in self.note_files(cfg) if (n := self._parse(p))]

    # -- tools -------------------------------------------------------------
    def search(self, cfg: Config, query: str, limit: int = 20) -> list[dict]:
        """All query terms must match somewhere; title/tag/heading hits
        outrank body hits. A ``#tag`` term matches tags only."""
        terms = query.lower().split()
        if not terms:
            raise ValueError("notes search needs a query")
        results = []
        for note in self._notes(cfg):
            score, best_line, snippet = 0, 0, ""
            hay_title = " ".join([note["title"], Path(note["path"]).stem,
                                  *note["aliases"]]).lower()
            for term in terms:
                if term.startswith("#"):
                    if term[1:] not in note["tags"]:
                        score = -1
                        break
                    score += 8
                    continue
                if term in hay_title:
                    score += 10
                elif term in note["tags"]:
                    score += 8
                elif any(term in h.lower() for _, h in note["headings"]):
                    score += 5
                hits = [(i + 1, line) for i, line in enumerate(note["lines"])
                        if term in line.lower()]
                if hits:
                    score += min(len(hits), 5)
                    if not snippet:
                        best_line, snippet = hits[0][0], hits[0][1].strip()
                elif term not in hay_title and term not in note["tags"]:
                    score = -1
                    break
            if score > 0:
                results.append({"path": note["path"], "title": note["title"],
                                "line": best_line, "snippet": snippet[:200],
                                "tags": note["tags"], "score": score})
        results.sort(key=lambda r: (-r["score"], r["path"]))
        return results[:limit]

    def read(self, cfg: Config, path: str | Path, start: int = 1,
             count: int = 100) -> list[str]:
        self.check_permission(cfg, "notes_read")
        real = Path(os.path.realpath(Path(path).expanduser()))
        if not any(real == r or r in real.parents for r in self.roots(cfg)):
            raise PermissionError(
                f"note outside configured vaults/notes dirs: {real}")
        if real.suffix.lower() not in NOTE_EXTENSIONS:
            raise ValueError(f"not a note file: {real}")
        lines = real.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[max(start - 1, 0):max(start - 1, 0) + count]

    def tags(self, cfg: Config) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for note in self._notes(cfg):
            counts.update(note["tags"])
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))

    def backlinks(self, cfg: Config, title: str) -> list[dict]:
        wanted = title.strip().lower()
        out = []
        for note in self._notes(cfg):
            for link in note["links"]:
                target = link.strip().lower()
                if target == wanted or Path(target).stem == wanted:
                    out.append({"path": note["path"], "title": note["title"],
                                "link": link.strip()})
                    break
        return out

    def context(self, cfg: Config, query: str, max_chars: int = 4000) -> str:
        """Excerpt block for agent context, citing filenames, hard-capped."""
        blocks, used = [], 0
        for hit in self.search(cfg, query, limit=10):
            excerpt = "\n".join(self.read(
                cfg, hit["path"], start=max(hit["line"] - 2, 1), count=6))
            block = f"[{Path(hit['path']).name}] {hit['title']}\n{excerpt}"
            if used + len(block) > max_chars:
                block = block[:max(max_chars - used, 0)]
            if block:
                blocks.append(block)
                used += len(block) + 2
            if used >= max_chars:
                break
        return "\n\n".join(blocks)

    def execute(self, tool_name: str, args: dict, context: dict):
        cfg = context["config"]
        if tool_name == "search":
            return self.search(cfg, args["query"], int(args.get("limit", 20)))
        if tool_name == "read":
            return self.read(cfg, args["path"], int(args.get("start", 1)),
                             int(args.get("count", 100)))
        if tool_name == "tags":
            return self.tags(cfg)
        if tool_name == "backlinks":
            return self.backlinks(cfg, args["title"])
        if tool_name == "context":
            return self.context(cfg, args["query"],
                                int(args.get("max_chars", 4000)))
        raise ValueError(f"unknown knowledge_notes tool: {tool_name!r}")
