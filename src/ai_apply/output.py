"""No-prose terminal output: bold ANSI badges + summary metrics.

Default mode: zero conversational prose, crisp status badges, end-of-run
summary (scanned, planned, applied, skipped, failed, elapsed). --verbose
adds resolved targets, backend, script contents and telemetry. --json
emits newline-delimited JSON events. Rich is used when installed, plain
ANSI otherwise, so the CLI works in a bare venv.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BOLD = "\033[1m"
RESET = "\033[0m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"


@dataclass
class Metrics:
    scanned: int = 0
    planned: int = 0
    applied: int = 0
    skipped: int = 0
    failed: int = 0
    started: float = field(default_factory=time.monotonic)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def as_dict(self) -> dict[str, Any]:
        return {"scanned": self.scanned, "planned": self.planned,
                "applied": self.applied, "skipped": self.skipped,
                "failed": self.failed, "elapsed": round(self.elapsed, 2)}


def _badge(label: str, colour: str) -> str:
    if not sys.stdout.isatty():
        return f"[{label}]"
    return f"{colour}{BOLD}[{label}]{RESET}"


class Output:
    def __init__(self, verbose: bool = False, json_mode: bool = False):
        self.verbose = verbose
        self.json_mode = json_mode

    def event(self, kind: str, **fields: Any) -> None:
        if self.json_mode:
            print(json.dumps({"event": kind, **fields}), flush=True)

    def line(self, text: str = "") -> None:
        if not self.json_mode:
            print(text)

    def ok(self, text: str) -> None:
        self.event("ok", message=text)
        self.line(f"{_badge('OK', GREEN)} {text}")

    def info(self, text: str) -> None:
        self.event("info", message=text)
        self.line(f"{_badge('INFO', CYAN)} {text}")

    def warn(self, text: str) -> None:
        self.event("warn", message=text)
        self.line(f"{_badge('WARN', YELLOW)} {text}")

    def error(self, text: str) -> None:
        self.event("error", message=text)
        print(f"{_badge('ERROR', RED)} {text}", file=sys.stderr)

    def verbose_line(self, text: str) -> None:
        if self.verbose:
            self.line(f"  {text}")

    def approval_card(self, plan: Any, cwd: Path) -> None:
        self.event("approval_required", command=plan.command,
                   targets=[str(t) for t in plan.targets])
        if self.json_mode:
            return
        print(f"{BOLD}About to do:{RESET} {plan.summary}")
        print(f"  cwd: {cwd}")
        for target in plan.targets:
            print(f"  target: {target}")
        if plan.script_path:
            print(f"  script: {plan.script_path}")
            print(plan.script_path.read_text(encoding="utf-8"))
        else:
            print(f"  command: {plan.command}")
        if plan.destructive:
            print(f"{RED}{BOLD}DESTRUCTIVE:{RESET} this may delete, "
                  "overwrite, or change permissions recursively.")

    def summary(self, metrics: Metrics) -> None:
        self.event("final_summary", **metrics.as_dict())
        if self.json_mode:
            return
        d = metrics.as_dict()
        print(f"{BOLD}Summary:{RESET} " + "  ".join(f"{k}={v}" for k, v in d.items()))
