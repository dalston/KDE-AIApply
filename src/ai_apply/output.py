"""No-prose terminal output: bold ANSI badges + summary metrics.

Default mode: zero conversational prose, crisp status badges, end-of-run
summary (scanned, planned, applied, skipped, failed, elapsed). --verbose
adds coloured detail lines (backend, think, targets, telemetry) and
implies colour; plain output is coloured only on a tty. ``NO_COLOR``
disables colour always, and --json emits newline-delimited JSON events
with no ANSI at all. Plain ANSI only, so the CLI works in a bare venv.
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
MAGENTA = "\033[35m"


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


class Output:
    def __init__(self, verbose: bool = False, json_mode: bool = False,
                 color: bool | None = None, sink: Any | None = None,
                 quiet: bool = False):
        self.verbose = verbose
        self.json_mode = json_mode
        self.sink = sink  # lib.events.EventSink (daemon/GUI frontends)
        self.quiet = quiet  # daemon: events only, no local printing
        if color is None:
            # --verbose asks for coloured output explicitly; otherwise
            # colour only on a real terminal. NO_COLOR always wins.
            color = (verbose or sys.stdout.isatty()) \
                and "NO_COLOR" not in os.environ \
                and os.environ.get("TERM") != "dumb"
        self.color = bool(color) and not json_mode

    def paint(self, text: str, *codes: str) -> str:
        if not self.color or not codes:
            return text
        return "".join(codes) + text + RESET

    def _badge(self, label: str, colour: str) -> str:
        return self.paint(f"[{label}]", colour, BOLD)

    def emit(self, kind: str, text: str = "", **fields: Any) -> None:
        if self.sink is not None:
            from .lib.events import Event
            self.sink.emit(Event(kind=kind, text=text, fields=fields))

    def event(self, kind: str, **fields: Any) -> None:
        self.emit(kind, str(fields.get("message") or fields.get("text", "")),
                  **{k: v for k, v in fields.items() if k != "text"})
        if self.json_mode:
            print(json.dumps({"event": kind, **fields}), flush=True)

    def token(self, chunk: str) -> None:
        """One streamed chunk: printed live, emitted for frontends."""
        self.emit("token", chunk)
        if not self.json_mode and not self.quiet:
            sys.stdout.write(chunk)
            sys.stdout.flush()

    def line(self, text: str = "") -> None:
        self.emit("line", text)
        if not self.json_mode and not self.quiet:
            print(text)

    def ok(self, text: str) -> None:
        self.event("ok", message=text)
        self.line(f"{self._badge('OK', GREEN)} {text}")

    def info(self, text: str) -> None:
        self.event("info", message=text)
        self.line(f"{self._badge('INFO', CYAN)} {text}")

    def warn(self, text: str) -> None:
        self.event("warn", message=text)
        self.line(f"{self._badge('WARN', YELLOW)} {text}")

    def error(self, text: str) -> None:
        self.event("error", message=text)
        if not self.quiet:
            print(f"{self._badge('ERROR', RED)} {text}", file=sys.stderr)

    def verbose_line(self, text: str) -> None:
        if self.verbose:
            self.emit("verbose", text)
            if not self.json_mode and not self.quiet:
                print(self.paint(f"  {text}", CYAN))

    def approval_card(self, plan: Any, cwd: Path) -> None:
        self.event("approval_required", command=plan.command,
                   summary=plan.summary, destructive=plan.destructive,
                   cwd=str(cwd),
                   script=(plan.script_path.read_text(encoding="utf-8")
                           if plan.script_path else ""),
                   targets=[str(t) for t in plan.targets])
        if self.json_mode or self.quiet:
            return
        print(self.paint("About to do:", BOLD, MAGENTA) + f" {plan.summary}")
        print(f"  cwd: {cwd}")
        for target in plan.targets:
            print(f"  target: {target}")
        if plan.script_path:
            print(f"  script: {plan.script_path}")
            print(plan.script_path.read_text(encoding="utf-8"))
        else:
            print("  command: " + self.paint(plan.command, GREEN))
        if plan.destructive:
            print(self.paint("DESTRUCTIVE:", RED, BOLD)
                  + " this may delete, overwrite, or change "
                    "permissions recursively.")

    def summary(self, metrics: Metrics) -> None:
        self.event("final_summary", **metrics.as_dict())
        if self.json_mode or self.quiet:
            return
        d = metrics.as_dict()
        print(self.paint("Summary:", BOLD, CYAN) + " "
              + "  ".join(f"{k}={v}" for k, v in d.items()))
