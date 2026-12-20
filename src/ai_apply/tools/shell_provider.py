"""Built-in shell tool: one gated Bash one-liner per call.

This keeps tool-calling mode at least as capable as the JSON-plan
path (which could propose any one-liner). Same rules: exec_oneliner
permission, approval gate before it runs, destructive commands need
a destructive verb in the prompt (ToolSpec.destructive_arg), output
captured and capped for the model. Multi-step scripts stay on the
JSON-plan fallback path, where the full source is reviewable.
"""
from __future__ import annotations

import subprocess
from typing import Any

from ..config import Config
from ..plugins.base import RiskLevel
from .provider import ToolProvider, ToolSpec


class ShellToolProvider(ToolProvider):
    name = "shell"

    def list_tools(self, cfg: Config) -> list[ToolSpec]:
        if not cfg.has_permission("exec_oneliner"):
            return []
        return [ToolSpec(
            provider=self.name, local_name="run_oneliner",
            description="Run a single Bash command locally (gated by "
                        "user approval). Quote every path. Prefer the "
                        "filesystem/notes tools when they fit.",
            parameters={"type": "object", "properties": {
                "command": {"type": "string",
                            "description": "Single-line Bash command"}},
                "required": ["command"]},
            risk=RiskLevel.MODIFY, destructive_arg="command")]

    def call(self, cfg: Config, tool: str, args: dict[str, Any]) -> Any:
        if tool != "run_oneliner":
            raise ValueError(f"unknown shell tool: {tool!r}")
        if not cfg.has_permission("exec_oneliner"):
            raise PermissionError(
                "permission 'exec_oneliner' is disabled in config "
                "[permissions]; nothing executed")
        command = str(args.get("command", "")).strip()
        if not command or "\n" in command:
            raise ValueError("run_oneliner needs a single-line command")
        try:
            proc = subprocess.run(["bash", "-c", command], check=False,
                                  timeout=cfg.timeout_seconds,
                                  capture_output=True, text=True)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"command timed out after {cfg.timeout_seconds}s") from exc
        return {"exit_code": proc.returncode,
                "stdout": proc.stdout[-4000:],
                "stderr": proc.stderr[-2000:]}
