"""Path / glob / list-file / INI-group target resolution.

Inputs: direct paths, shell globs (``*.log``, ``src/**/*.py``), ``--list-file``
(one target per line, ``#`` comments, blank lines ignored) and INI groups::

    [logs]
    /var/log/*.log
    ~/notes/*.md

``--group <name>`` (repeatable) selects groups; omitted runs all groups.
Resolution is deterministic: sorted, deduplicated, symlinks resolved.
``@set`` / ``@last`` references are expanded by the session store in cli.py.
"""
from __future__ import annotations

import glob as globmod
import os
import re
from pathlib import Path

_GROUP_RE = re.compile(r"^\s*\[([A-Za-z0-9_.-]+)\]\s*$")


def parse_groups(text: str) -> dict[str, list[str]]:
    """Parse INI-style groups. Lines before any header go to ``default``."""
    groups: dict[str, list[str]] = {"default": []}
    current = "default"
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if match := _GROUP_RE.match(line):
            current = match.group(1)
            groups.setdefault(current, [])
            continue
        groups[current].append(line)
    return {k: v for k, v in groups.items() if v}


def parse_list_file(path: str | Path) -> dict[str, list[str]]:
    return parse_groups(Path(path).expanduser().read_text(encoding="utf-8"))


def select_groups(groups: dict[str, list[str]],
                  wanted: list[str] | None) -> list[str]:
    """Return the raw patterns for the requested groups, in file order."""
    if not wanted:
        out: list[str] = []
        for name in groups:
            out.extend(groups[name])
        return out
    out = []
    for name in wanted:
        if name not in groups:
            raise ValueError(f"unknown group: {name!r} (have: {sorted(groups)})")
        out.extend(groups[name])
    return out


def _expand_one(pattern: str, cwd: Path) -> list[Path]:
    expanded = os.path.expanduser(os.path.expandvars(pattern))
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    text = str(candidate)
    if any(ch in text for ch in "*?["):
        hits = globmod.glob(text, recursive=True)
        return [Path(h) for h in hits]
    return [candidate] if candidate.exists() else []


def resolve_targets(patterns: list[str], cwd: str | Path | None = None) -> list[Path]:
    """Resolve patterns to existing, real paths, sorted and deduplicated."""
    base = Path(cwd) if cwd else Path.cwd()
    seen: set[Path] = set()
    out: list[Path] = []
    for pattern in patterns:
        for hit in _expand_one(pattern, base):
            real = Path(os.path.realpath(hit))
            if real not in seen:
                seen.add(real)
                out.append(real)
    return sorted(out)


def resolve_list_file(path: str | Path,
                      groups: list[str] | None = None,
                      cwd: str | Path | None = None) -> list[Path]:
    parsed = parse_list_file(path)
    return resolve_targets(select_groups(parsed, groups), cwd=cwd)


def expand_directories(paths: list[Path]) -> list[Path]:
    """Expand directories to the files directly inside them (non-recursive)."""
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            out.extend(sorted(p for p in path.iterdir() if p.is_file()))
        else:
            out.append(path)
    return out
