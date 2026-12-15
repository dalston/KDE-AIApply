"""doc_exporter plugin (Slice 3): export Markdown/text documents.

Zero new dependencies: Markdown, plain text and HTML are produced with
the standard library (headings, lists, code fences, tables, links,
emphasis preserved). PDF, ODT and DOCX go through ``pandoc`` when it is
installed; when it is not, the error names the package instead of
failing obscurely. Writes are atomic and never overwrite silently --
``overwrite=True`` (CLI ``--force``) is required for an existing file.
Input and output paths are scope-checked against config.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import Config
from .base import Plugin, RiskLevel, ToolDef

NATIVE_FORMATS = ("md", "txt", "html")
PANDOC_FORMATS = ("pdf", "odt", "docx")
_FORMAT_ALIASES = {"markdown": "md", "text": "txt", "htm": "html"}


def normalise_format(value: str) -> str:
    fmt = _FORMAT_ALIASES.get(value.strip().lower().lstrip("."),
                              value.strip().lower().lstrip("."))
    if fmt not in NATIVE_FORMATS + PANDOC_FORMATS:
        raise ValueError(
            f"unsupported export format {value!r}; choose from "
            f"{', '.join(NATIVE_FORMATS + PANDOC_FORMATS)}")
    return fmt


def _inline(text: str) -> str:
    """Markdown inline markup -> HTML, escaping everything else first."""
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", text)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
                  r'<a href="\2">\1</a>', text)


def markdown_to_html(source: str, title: str = "Document") -> str:
    body: list[str] = []
    lines, i = source.splitlines(), 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            code = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            body.append("<pre><code>" + html.escape("\n".join(code))
                        + "</code></pre>")
        elif match := re.match(r"^(#{1,6})\s+(.*\S)\s*$", line):
            level = len(match.group(1))
            body.append(f"<h{level}>{_inline(match.group(2))}</h{level}>")
        elif re.match(r"^\s*\|.*\|\s*$", line) and i + 1 < len(lines) \
                and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            rows = []
            while i < len(lines) and re.match(r"^\s*\|.*\|\s*$", lines[i]):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            head, *rest = rows or [[]]
            body.append("<table><thead><tr>" + "".join(
                f"<th>{_inline(c)}</th>" for c in head) + "</tr></thead>"
                "<tbody>" + "".join(
                    "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row)
                    + "</tr>" for row in rest) + "</tbody></table>")
            continue
        elif re.match(r"^\s*[-*]\s+", line):
            items = []
            while i < len(lines) and re.match(r"^\s*[-*]\s+", lines[i]):
                items.append(re.sub(r"^\s*[-*]\s+", "", lines[i]))
                i += 1
            body.append("<ul>" + "".join(f"<li>{_inline(x)}</li>"
                                         for x in items) + "</ul>")
            continue
        elif re.match(r"^\s*\d+[.)]\s+", line):
            items = []
            while i < len(lines) and re.match(r"^\s*\d+[.)]\s+", lines[i]):
                items.append(re.sub(r"^\s*\d+[.)]\s+", "", lines[i]))
                i += 1
            body.append("<ol>" + "".join(f"<li>{_inline(x)}</li>"
                                         for x in items) + "</ol>")
            continue
        elif line.strip():
            body.append(f"<p>{_inline(line.strip())}</p>")
        i += 1
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            f"<title>{html.escape(title)}</title></head><body>\n"
            + "\n".join(body) + "\n</body></html>\n")


def markdown_to_text(source: str) -> str:
    out = []
    for line in source.splitlines():
        if line.startswith("```"):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = line.replace("**", "").replace("`", "")
        if re.match(r"^\s*\|[\s:|-]+\|\s*$", line):
            continue
        out.append(line)
    return "\n".join(out).strip() + "\n"


class DocExporterPlugin(Plugin):
    def __init__(self, runner: Callable | None = None,
                 which: Callable[[str], str | None] | None = None) -> None:
        super().__init__(
            name="doc_exporter", version="0.2.0", risk_level=RiskLevel.MODIFY,
            permissions_required=["doc_export", "fs_create"],
            tools=[
                ToolDef("export", "Export a document to another format",
                        {"input": "str", "output": "str", "overwrite": "bool"}),
                ToolDef("formats", "Formats available here (pandoc?)", {}),
            ])
        self._run = runner or subprocess.run
        self._which = which or shutil.which

    def formats(self, cfg: Config) -> dict[str, Any]:
        pandoc = self._which("pandoc")
        return {"native": list(NATIVE_FORMATS),
                "pandoc": list(PANDOC_FORMATS) if pandoc else [],
                "pandoc_path": pandoc}

    def _checked(self, cfg: Config, path: str | Path, *,
                 must_exist: bool) -> Path:
        real = Path(os.path.realpath(Path(path).expanduser()))
        if not cfg.is_allowed(real):
            raise PermissionError(f"path outside allowed scope: {real}")
        if must_exist and not real.is_file():
            raise FileNotFoundError(f"input document not found: {real}")
        return real

    def export(self, cfg: Config, input_path: str | Path,
               output_path: str | Path, overwrite: bool = False) -> dict:
        self.check_permission(cfg, "doc_export")
        self.check_permission(cfg, "fs_create")
        src = self._checked(cfg, input_path, must_exist=True)
        dst = self._checked(cfg, output_path, must_exist=False)
        fmt = normalise_format(dst.suffix)
        if dst.exists() and not overwrite:
            raise FileExistsError(
                f"{dst} exists; pass --force to overwrite")
        if fmt in PANDOC_FORMATS:
            self._export_pandoc(src, dst, fmt)
        else:
            source = src.read_text(encoding="utf-8", errors="replace")
            if fmt == "md":
                content = source if source.endswith("\n") else source + "\n"
            elif fmt == "txt":
                content = markdown_to_text(source)
            else:
                content = markdown_to_html(source, title=src.stem)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(dst.suffix + ".aia-tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, dst)
        return {"input": str(src), "output": str(dst), "format": fmt,
                "bytes": dst.stat().st_size}

    def _export_pandoc(self, src: Path, dst: Path, fmt: str) -> None:
        pandoc = self._which("pandoc")
        if not pandoc:
            raise RuntimeError(
                f"{fmt} export needs pandoc; install it "
                "(openSUSE: sudo zypper install pandoc) "
                "or export to md/txt/html, which need nothing")
        dst.parent.mkdir(parents=True, exist_ok=True)
        proc = self._run([pandoc, str(src), "-o", str(dst)],
                         capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not dst.is_file():
            detail = (proc.stderr or "").strip().splitlines()
            raise RuntimeError(
                f"pandoc {fmt} export failed: "
                f"{detail[0] if detail else proc.returncode}")

    def execute(self, tool_name: str, args: dict, context: dict):
        cfg = context["config"]
        if tool_name == "export":
            return self.export(cfg, args["input"], args["output"],
                               bool(args.get("overwrite", False)))
        if tool_name == "formats":
            return self.formats(cfg)
        raise ValueError(f"unknown doc_exporter tool: {tool_name!r}")
