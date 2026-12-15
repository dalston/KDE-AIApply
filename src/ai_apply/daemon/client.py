"""aiad client: what frontends use. Renders daemon events locally
and answers approval_input by asking the user on this terminal --
the gate stays with the human, wherever the daemon runs."""
from __future__ import annotations

import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..lib.events import Event
from ..output import Output
from .protocol import decode, encode, socket_path


class DaemonUnavailable(RuntimeError):
    pass


class DaemonClient:
    def __init__(self, path: Path | None = None):
        self.path = path or socket_path()

    def _connect(self) -> socket.socket:
        if not self.path.exists():
            raise DaemonUnavailable(
                f"aiad not running (no socket at {self.path}); "
                "start it with: aia daemon start")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(str(self.path))
        except OSError as exc:
            raise DaemonUnavailable(f"aiad unreachable: {exc}") from exc
        return sock

    def request(self, message: dict[str, Any]) -> Event:
        with self._connect() as sock:
            sock.sendall(encode(message))
            line = sock.makefile("rb").readline()
        if not line:
            raise DaemonUnavailable("aiad closed the connection")
        return Event.from_dict(decode(line))

    def ping(self) -> Event:
        return self.request({"type": "ping"})

    def status(self) -> Event:
        return self.request({"type": "status"})

    def shutdown(self) -> Event:
        return self.request({"type": "shutdown"})

    def prompt(self, prompt: str, targets: list[Path], *,
               session_id: str | None = None,
               flags: dict[str, Any] | None = None,
               out: Output | None = None,
               input_fn: Callable[[str], str] = input) -> int:
        out = out or Output()
        with self._connect() as sock:
            reader = sock.makefile("rb")
            sock.sendall(encode({
                "type": "prompt", "prompt": prompt,
                "targets": [str(t) for t in targets],
                "session_id": session_id, "flags": flags or {}}))
            for line in reader:
                event = Event.from_dict(decode(line))
                if event.kind == "done":
                    return int(event.fields.get("code", 1))
                if event.kind == "approval_input":
                    decision = input_fn(event.text)
                    sock.sendall(encode({"type": "approval",
                                         "decision": decision}))
                    continue
                self._render(out, event)
        return 1

    @staticmethod
    def _render(out: Output, event: Event) -> None:
        if event.kind == "token":
            sys.stdout.write(event.text)
            sys.stdout.flush()
        elif event.kind == "line":
            out.line(event.text)
        elif event.kind in ("ok", "info", "warn"):
            getattr(out, event.kind)(event.text)
        elif event.kind == "error":
            out.error(event.text)
        elif event.kind == "verbose":
            out.verbose_line(event.text)
        elif event.kind == "approval_required":
            f = event.fields
            out.line(f"About to do: {f.get('summary', '')}")
            out.line(f"  cwd: {f.get('cwd', '')}")
            for target in f.get("targets", []):
                out.line(f"  target: {target}")
            if f.get("script"):
                out.line(str(f["script"]))
            else:
                out.line(f"  command: {f.get('command', '')}")
            if f.get("destructive"):
                out.warn("DESTRUCTIVE: this may delete, overwrite, or "
                         "change permissions")
        elif event.kind == "final_summary":
            out.line("Summary: " + "  ".join(
                f"{k}={v}" for k, v in event.fields.items()
                if k != "message"))
