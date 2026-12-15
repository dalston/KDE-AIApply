"""plasma_clipboard plugin (Slice 3): KDE Plasma 6 clipboard, text only.

Backend order, Wayland first and X11 last (per ROADMAP):
  1. ``wl-paste`` / ``wl-copy`` (wl-clipboard) -- text moves over stdin,
     so clipboard contents never appear in a process argument list.
  2. Klipper over D-Bus via ``qdbus6``/``qdbus``
     (``org.kde.klipper /klipper``). Read is fine; write passes the text
     as an argument, so it is only a fallback when wl-copy is absent.
  3. ``xclip``, then ``xsel`` (X11 / XWayland fallback only).

The runner and ``which`` lookup are injectable so tests never touch a
real clipboard. A backend that is present but fails (no compositor, no
D-Bus session, empty selection) falls through to the next one; if none
work, ``ClipboardUnavailable`` says what to install for the session type.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

from ..config import Config
from .base import Plugin, RiskLevel, ToolDef

Runner = Callable[..., subprocess.CompletedProcess]
_KLIPPER = ["org.kde.klipper", "/klipper", "org.kde.klipper.klipper"]


class ClipboardUnavailable(RuntimeError):
    """No clipboard backend worked in this session."""


class PlasmaClipboardPlugin(Plugin):
    def __init__(self, runner: Runner | None = None,
                 which: Callable[[str], str | None] | None = None,
                 environ: Mapping[str, str] | None = None) -> None:
        super().__init__(
            name="plasma_clipboard", version="0.2.0",
            risk_level=RiskLevel.MODIFY,
            permissions_required=["clipboard_read", "clipboard_write"],
            tools=[
                ToolDef("get", "Read clipboard text", {}),
                ToolDef("set", "Replace clipboard text", {"text": "str"}),
                ToolDef("status", "Which clipboard backends are usable", {}),
            ])
        self._run = runner or subprocess.run
        self._which = which or shutil.which
        self._environ = environ if environ is not None else os.environ

    # -- backend plumbing ----------------------------------------------------
    def _attempts(self, writing: bool) -> list[tuple[str, list[str]]]:
        attempts: list[tuple[str, list[str]]] = []
        if self._which("wl-copy" if writing else "wl-paste"):
            attempts.append(("wl-clipboard (Wayland)",
                             ["wl-copy"] if writing
                             else ["wl-paste", "--no-newline"]))
        qdbus = self._which("qdbus6") or self._which("qdbus")
        if qdbus:
            method = "setClipboardContents" if writing else "getClipboardContents"
            attempts.append(("Klipper (D-Bus)", [qdbus, *_KLIPPER, method]))
        if self._which("xclip"):
            attempts.append(("xclip (X11)", ["xclip", "-selection", "clipboard",
                                             "-i" if writing else "-o"]))
        if self._which("xsel"):
            attempts.append(("xsel (X11)", ["xsel", "--clipboard",
                                            "--input" if writing else "--output"]))
        return attempts

    def _call(self, cmd: list[str], text: str | None) -> str:
        proc = self._run(cmd, input=text, capture_output=True, text=True,
                         timeout=10)
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            raise ClipboardUnavailable(
                f"{cmd[0]} failed: {detail[0] if detail else proc.returncode}")
        return proc.stdout or ""

    def _unavailable(self, tried: list[str]) -> ClipboardUnavailable:
        session = self._environ.get("XDG_SESSION_TYPE", "")
        if session == "wayland" or self._environ.get("WAYLAND_DISPLAY"):
            hint = "install wl-clipboard (wl-copy/wl-paste) for Wayland"
        elif session == "x11" or self._environ.get("DISPLAY"):
            hint = "install xclip or xsel for X11"
        else:
            hint = ("no graphical session detected; run inside the Plasma "
                    "session (wl-clipboard on Wayland, xclip on X11)")
        tried_text = f" (tried: {', '.join(tried)})" if tried else ""
        return ClipboardUnavailable(f"clipboard unavailable{tried_text}; {hint}")

    # -- tools ---------------------------------------------------------------
    def get_text(self, cfg: Config) -> str:
        self.check_permission(cfg, "clipboard_read")
        tried = []
        for name, cmd in self._attempts(writing=False):
            try:
                return self._call(cmd, None)
            except (ClipboardUnavailable, OSError, subprocess.TimeoutExpired):
                tried.append(name)
        raise self._unavailable(tried)

    def set_text(self, cfg: Config, text: str) -> str:
        """Replace the clipboard; returns the backend that took it."""
        self.check_permission(cfg, "clipboard_write")
        tried = []
        for name, cmd in self._attempts(writing=True):
            # Klipper takes the text as an argv entry; every other backend
            # reads it from stdin, keeping it out of the process list.
            argv = [*cmd, text] if name.startswith("Klipper") else cmd
            try:
                self._call(argv, None if argv is not cmd else text)
                return name
            except (ClipboardUnavailable, OSError, subprocess.TimeoutExpired):
                tried.append(name)
        raise self._unavailable(tried)

    def status(self, cfg: Config) -> dict[str, Any]:
        return {
            "session": self._environ.get("XDG_SESSION_TYPE", "unknown"),
            "read_backends": [n for n, _ in self._attempts(writing=False)],
            "write_backends": [n for n, _ in self._attempts(writing=True)],
            "can_read": "clipboard_read" in self.effective_permissions(cfg),
            "can_write": "clipboard_write" in self.effective_permissions(cfg),
        }

    def execute(self, tool_name: str, args: dict, context: dict):
        cfg = context["config"]
        if tool_name == "get":
            return self.get_text(cfg)
        if tool_name == "set":
            return self.set_text(cfg, str(args["text"]))
        if tool_name == "status":
            return self.status(cfg)
        raise ValueError(f"unknown plasma_clipboard tool: {tool_name!r}")
