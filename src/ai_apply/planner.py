"""Planner: choose tool call vs one-liner vs temp script.

Local-first: do not round-trip large file contents through the LLM when a
standard command or a small local script does the job. One-liner when a
single standard command suffices; temp Bash/Python script (mkdtemp,
chmod 0700) for multi-step logic, regex transforms, bulk renames, loops or
batch conversions; tool call for scoped filesystem reads/writes.

Multi-step prompts are not planned locally: ``plan()`` returns a tool plan
carrying the original prompt, the agent asks the LLM, and
``plan_from_llm()`` validates the reply into an executable Plan. A reply
that does not validate raises ``ValueError`` and nothing is executed.
"""
from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config

MULTI_STEP = re.compile(
    r"\b(rename all|bulk|batch|every file|all files|for each|loop|"
    r"convert all|replace .* in .* files)\b", re.IGNORECASE)
DESTRUCTIVE = re.compile(
    r"\b(rm\s+-rf?|rm\s+.*\*|chmod|chown|mv\s+.*\s+\S+|dd\s|mkfs|>\s*/dev|"
    r"gio\s+trash|shutil\.rmtree|os\.remove|os\.unlink|"
    r"Path\([^)]*\)\.unlink)\b")
MUTATING = re.compile(
    r"\b(rm|mv|cp|mkdir|touch|tee|chmod|chown|ln|install|truncate)\b|"
    r"gio\s+trash|sed\s+-i|>>?\s*\S|shutil\.(move|copy|rmtree)|"
    r"os\.(remove|unlink|rename|replace|mkdir)")
# Prompts that ask for an answer, not an action. These never become
# executable plans: the agent answers from context instead. (Dec 14,
# 2026: "summarize my notes on ansible" was planned as `gio trash ...`
# and auto-approved -- the failure this guard exists to prevent.)
READ_ONLY = re.compile(
    r"^\s*(summarise|summarize|summary|explain|describe|review|analyse|"
    r"analyze|compare|what|why|how|who|when|where|which|tell me|"
    r"give me|outline|overview)\b", re.IGNORECASE)
DESTRUCTIVE_VERBS = re.compile(
    r"\b(delete|trash|remove|erase|wipe|rename|move|chmod|chown|"
    r"overwrite|replace|convert|clean ?up|purge|archive)\b", re.IGNORECASE)
# "write/create/draft/generate a ... file" asks for file *content*, not
# a shell command. Those prompts generate the content directly and
# write it behind the approval gate -- no fragile JSON-escaped script.
WRITE_FILE = re.compile(
    r"^\s*(write|create|draft|generate|compose|make)\b.*"
    r"\b(file|script|config|rules|ledger|journal|note|document|"
    r"\.[a-z0-9]{1,8})\b", re.IGNORECASE)
_MAX_SOURCE = 20_000  # chars; a plan script is reviewable or it is refused


@dataclass
class Plan:
    kind: str  # "tool" | "oneliner" | "script" | "none"
    command: str = ""
    script_path: Path | None = None
    script_kind: str = ""  # "bash" | "python"
    targets: list[Path] = None  # type: ignore[assignment]
    summary: str = ""
    destructive: bool = False
    requires_approval: bool = True
    decision: str = ""  # set by the executor: "y" | "n" | "s" | ""
    more_steps: bool = False  # LLM: observe output, then plan again
    output: str = ""  # captured stdout+stderr, fed back as observation

    def __post_init__(self) -> None:
        if self.targets is None:
            self.targets = []
        self.refresh_destructive()

    def refresh_destructive(self) -> None:
        """Rescan command + script source (after an approval-gate edit)."""
        text = self.command
        if self.script_path and self.script_path.is_file():
            text += "\n" + self.script_path.read_text(
                encoding="utf-8", errors="replace")
        self.destructive = bool(DESTRUCTIVE.search(text))


def _shell_quote(path: Path) -> str:
    return "'" + str(path).replace("'", "'\\''") + "'"


def plan(prompt: str, targets: list[Path], cfg: Config,
         cwd: Path | None = None) -> Plan:
    workdir = cwd or Path.cwd()
    text = prompt.strip()
    lower = text.lower()
    if re.match(r"^(list|show)\b", lower):
        cmd = "ls -la " + " ".join(_shell_quote(t) for t in targets or [workdir])
        return Plan(kind="oneliner", command=cmd, targets=targets,
                    summary=f"List {' '.join(str(t) for t in targets) or str(workdir)}",
                    requires_approval=False)
    if re.match(r"^(find|search)\b", lower):
        pattern = text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ""
        return Plan(kind="tool", command=f"filesystem.search {pattern!r}",
                    targets=targets, summary=f"Search for {pattern!r}",
                    requires_approval=False)
    if re.match(r"^count\b", lower):
        cmd = "find " + " ".join(_shell_quote(t) for t in targets or [workdir])
        cmd += " -type f | wc -l"
        return Plan(kind="oneliner", command=cmd, targets=targets,
                    summary="Count files in targets", requires_approval=False)
    # Everything else, multi-step included, goes to the LLM planner; the
    # agent recognises this tool plan by command == original prompt.
    return Plan(kind="tool", command=text, targets=targets,
                summary=f"Planned action: {text}", requires_approval=True)


def _strip_fences(source: str) -> str:
    source = source.strip()
    match = re.match(r"^```[A-Za-z0-9_-]*\n(.*)\n```$", source, re.DOTALL)
    return match.group(1).strip() if match else source


def _normalise_script(source: str, kind: str) -> str:
    source = _strip_fences(source)
    if not source:
        raise ValueError("LLM script plan has empty source")
    if len(source) > _MAX_SOURCE:
        raise ValueError(
            f"LLM script plan too large to review ({len(source)} chars)")
    lines = source.splitlines()
    if kind == "bash":
        if not lines[0].startswith("#!"):
            lines.insert(0, "#!/usr/bin/env bash")
        if not any("set -e" in line for line in lines[:5]):
            lines.insert(1, "set -euo pipefail")
    elif not lines[0].startswith("#!"):
        lines.insert(0, "#!/usr/bin/env python3")
    return "\n".join(lines) + "\n"


def plan_from_llm(data: Any, targets: list[Path]) -> Plan:
    """Validate an LLM plan reply into an executable Plan, or raise.

    Accepted shapes:
      {"kind": "oneliner", "command": "...", "summary": "..."}
      {"kind": "script", "script_kind": "bash"|"python",
       "source": "...", "summary": "..."}   ("command" accepted for source)
      {"kind": "done", "summary": "..."}     (multi-step loop finished)
    Any plan may carry "more_steps": true to continue the agent loop.
    """
    if not isinstance(data, dict):
        raise ValueError("LLM plan is not a JSON object")
    kind = str(data.get("kind", "")).strip().lower()
    summary = str(data.get("summary", "")).strip() or "LLM-planned action"
    more_steps = bool(data.get("more_steps"))
    if kind == "done":
        return Plan(kind="done", targets=targets, summary=summary,
                    requires_approval=False)
    if kind == "oneliner":
        command = _strip_fences(str(data.get("command", "")))
        if not command or "\n" in command:
            raise ValueError("LLM oneliner plan needs a single-line command")
        return Plan(kind="oneliner", command=command, targets=targets,
                    summary=summary, requires_approval=True,
                    more_steps=more_steps)
    if kind == "script":
        script_kind = str(data.get("script_kind", "bash")).strip().lower()
        if script_kind not in ("bash", "python"):
            raise ValueError(f"unknown script_kind: {script_kind!r}")
        source = _normalise_script(
            str(data.get("source") or data.get("command") or ""), script_kind)
        path = write_temp_script(source, script_kind)
        return Plan(kind="script", command=str(path), script_path=path,
                    script_kind=script_kind, targets=targets,
                    summary=summary, requires_approval=True,
                    more_steps=more_steps)
    raise ValueError(f"LLM plan kind {kind!r} is not executable "
                     "(expected 'oneliner' or 'script')")


def validate_intent(prompt: str, planned: Plan) -> Plan:
    """Refuse plans the prompt never asked for. Raises ValueError.

    - Read-only prompts (summarize/explain/what/...) never execute a
      mutating plan; the agent answers those from context instead.
    - Destructive plans require a destructive verb in the prompt, so
      --auto-approve can never turn a benign request into a deletion.
    """
    text = planned.command
    if planned.script_path and planned.script_path.is_file():
        text += "\n" + planned.script_path.read_text(
            encoding="utf-8", errors="replace")
    if READ_ONLY.search(prompt) and MUTATING.search(text):
        raise ValueError(
            "read-only request produced a mutating plan "
            f"({planned.summary or planned.command}); refusing")
    if planned.destructive and not DESTRUCTIVE_VERBS.search(prompt):
        raise ValueError(
            "destructive plan but the request never asked for deletion, "
            f"renaming, or overwriting ({planned.summary or planned.command}); "
            "refusing")
    return planned


def write_temp_script(source: str, kind: str) -> Path:
    """Write a temp script under mkdtemp(prefix=aia_), chmod 0700."""
    suffix = ".sh" if kind == "bash" else ".py"
    directory = tempfile.mkdtemp(prefix="aia_")
    path = Path(directory) / f"aia_script{suffix}"
    path.write_text(source, encoding="utf-8")
    os.chmod(path, 0o700)
    return path
