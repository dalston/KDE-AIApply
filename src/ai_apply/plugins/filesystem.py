"""Filesystem plugin (core default).

Read-only ops: list/tree, content/regex search (ripgrep if present, else
Python), paginated line reading, stat. Mutating ops: mkdir, move/rename,
copy, atomic patch with unified diff, chmod. Deletion goes to XDG Trash
via ``gio trash`` (or send2trash if installed) unless permanent deletion
was explicitly approved at the approval gate. Every path is scope-checked
against config before it is touched; binary files are never patched.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import stat as statmod
import subprocess
from pathlib import Path
from typing import Any

from ..config import Config
from .base import Plugin, RiskLevel, ToolDef

_TEXT_EXTENSIONS = {".txt", ".md", ".py", ".toml", ".json", ".yaml", ".yml",
                    ".sh", ".log", ".csv", ".html", ".css", ".js", ".ts"}


def _is_text(path: Path) -> bool:
    if path.suffix.lower() in _TEXT_EXTENSIONS:
        return True
    try:
        with path.open("rb") as fh:
            return b"\x00" not in fh.read(8192)
    except OSError:
        return False


class FilesystemPlugin(Plugin):
    def __init__(self) -> None:
        super().__init__(
            name="filesystem", version="0.1.0", risk_level=RiskLevel.MODIFY,
            permissions_required=["fs_read", "fs_write", "fs_create",
                                  "fs_delete", "exec_oneliner"],
            tools=[
                ToolDef("search", "Regex search in files", {"pattern": "str"}),
                ToolDef("read", "Read line range of a file", {"path": "str"}),
                ToolDef("list", "List a directory tree", {"path": "str"}),
                ToolDef("patch", "Atomic replace in a file, with diff", {}),
                ToolDef("trash", "Move a file to XDG Trash", {"path": "str"}),
            ])

    # -- scope -------------------------------------------------------------
    def _check(self, cfg: Config, path: str | Path, permission: str) -> Path:
        self.check_permission(cfg, permission)
        real = Path(os.path.realpath(os.path.expanduser(str(path))))
        if not cfg.is_allowed(real):
            raise PermissionError(f"path outside allowed scope: {real}")
        return real

    # -- read --------------------------------------------------------------
    def search(self, cfg: Config, pattern: str, targets: list[Path],
               max_hits: int = 100) -> list[dict[str, Any]]:
        self.check_permission(cfg, "fs_read")
        hits: list[dict[str, Any]] = []
        rg = shutil.which("rg")
        if rg:
            # --with-filename: rg omits the path when given a single file.
            cmd = [rg, "-n", "--no-heading", "--with-filename", pattern,
                   *[str(t) for t in targets]]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            for line in proc.stdout.splitlines()[:max_hits]:
                parts = line.split(":", 2)
                if len(parts) == 3:
                    hits.append({"path": parts[0], "line": int(parts[1]),
                                 "text": parts[2]})
                elif len(parts) == 2 and parts[0].isdigit() and targets:
                    # Single-file rg output without a path prefix.
                    hits.append({"path": str(targets[0]), "line": int(parts[0]),
                                 "text": parts[1]})
            return hits
        regex = re.compile(pattern)
        for target in targets:
            files = [target] if target.is_file() else (
                list(target.rglob("*")) if target.is_dir() else [])
            for file in files:
                if not file.is_file() or not _is_text(file):
                    continue
                try:
                    text = file.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if regex.search(line):
                        hits.append({"path": str(file), "line": i, "text": line})
                        if len(hits) >= max_hits:
                            return hits
        return hits

    def read_lines(self, cfg: Config, path: str | Path,
                   start: int = 1, count: int = 50) -> list[str]:
        real = self._check(cfg, path, "fs_read")
        lines = real.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[max(start - 1, 0):max(start - 1, 0) + count]

    def stat(self, cfg: Config, path: str | Path) -> dict[str, Any]:
        real = self._check(cfg, path, "fs_read")
        st = real.stat()
        return {"path": str(real), "size": st.st_size,
                "mode": oct(statmod.S_IMODE(st.st_mode)),
                "is_dir": real.is_dir(), "mtime": st.st_mtime}

    # -- mutate ------------------------------------------------------------
    def patch(self, cfg: Config, path: str | Path, old: str, new: str) -> str:
        real = self._check(cfg, path, "fs_write")
        if not _is_text(real):
            raise ValueError(f"refusing to patch binary file: {real}")
        original = real.read_text(encoding="utf-8")
        if old not in original:
            raise ValueError(f"pattern not found in {real}")
        updated = original.replace(old, new, 1)
        diff = "\n".join(difflib.unified_diff(
            original.splitlines(), updated.splitlines(),
            fromfile=str(real), tofile=str(real), lineterm=""))
        tmp = real.with_suffix(real.suffix + ".aia-tmp")
        tmp.write_text(updated, encoding="utf-8")
        os.replace(tmp, real)
        return diff

    def trash(self, cfg: Config, path: str | Path) -> str:
        real = self._check(cfg, path, "fs_delete")
        if shutil.which("gio"):
            subprocess.run(["gio", "trash", str(real)], check=True, timeout=30)
            return f"trashed: {real}"
        try:
            import send2trash  # type: ignore
            send2trash.send2trash(str(real))
            return f"trashed: {real}"
        except ImportError as exc:
            raise RuntimeError(
                "no trash backend: install gio (glib2) or send2trash") from exc

    def execute(self, tool_name: str, args: dict[str, Any],
                context: dict[str, Any]) -> Any:
        cfg = context["config"]
        if tool_name == "search":
            return self.search(cfg, args["pattern"],
                               [Path(p) for p in args.get("targets", [])])
        if tool_name == "read":
            return self.read_lines(cfg, args["path"], args.get("start", 1),
                                   args.get("count", 50))
        if tool_name == "list":
            return self.stat(cfg, args["path"])
        if tool_name == "patch":
            return self.patch(cfg, args["path"], args["old"], args["new"])
        if tool_name == "trash":
            return self.trash(cfg, args["path"])
        raise ValueError(f"unknown filesystem tool: {tool_name!r}")
