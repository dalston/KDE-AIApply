"""aiad server: shared sessions, plugin registry, approval queue.

Thread per connection; prompts run under a lock so approvals and
session writes never interleave. Socket is 0600, same-user only.
Every prompt/approval/shutdown lands in the audit log
(~/.local/share/aia/aiad-audit.jsonl) -- no prompt text secrets
beyond what the user typed, no file contents.
"""
from __future__ import annotations

import json
import os
import socket
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..agent import run_prompt
from ..config import Config, default_data_dir, load_config
from ..lib.events import Event
from ..output import Output
from ..plugins import default_registry
from ..session_store import SessionStore
from .protocol import PROTOCOL_VERSION, decode, encode, socket_path


class _ConnectionSink:
    def __init__(self, conn: socket.socket, lock: threading.Lock):
        self.conn, self.lock = conn, lock

    def emit(self, event: Event) -> None:
        with self.lock:
            self.conn.sendall(encode(event.as_dict()))


class DaemonServer:
    def __init__(self, cfg: Config | None = None,
                 path: Path | None = None, backend: Any | None = None):
        self.cfg = cfg or load_config()
        self.path = path or socket_path()
        self.backend = backend  # tests inject a fake
        self.registry = default_registry()
        self.store = SessionStore()
        self.started = time.time()
        self._prompt_lock = threading.Lock()
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self.audit_path = default_data_dir() / "aiad-audit.jsonl"

    # -- lifecycle ---------------------------------------------------
    def serve_forever(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self._sock.listen(8)
        self._sock.settimeout(0.5)
        self._audit("started", pid=os.getpid(), socket=str(self.path))
        try:
            while not self._stop.is_set():
                try:
                    conn, _ = self._sock.accept()
                except TimeoutError:
                    continue
                threading.Thread(target=self._handle, args=(conn,),
                                 daemon=True).start()
        finally:
            self._sock.close()
            self.path.unlink(missing_ok=True)
            self._audit("stopped")

    def stop(self) -> None:
        self._stop.set()

    def _audit(self, event: str, **fields: Any) -> None:
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(
                    {"ts": datetime.now(UTC).isoformat(),
                     "event": event, **fields}) + "\n")
        except OSError:
            pass

    # -- requests ----------------------------------------------------
    def _handle(self, conn: socket.socket) -> None:
        send_lock = threading.Lock()
        reader = conn.makefile("rb")
        try:
            for line in reader:
                if not line.strip():
                    continue
                try:
                    request = decode(line)
                except (ValueError, UnicodeDecodeError):
                    self._send(conn, send_lock, Event(
                        "error", "bad JSON line"))
                    continue
                if not self._dispatch(conn, reader, send_lock, request):
                    break
        except OSError:
            pass
        finally:
            conn.close()

    def _send(self, conn, lock, event: Event) -> None:
        with lock:
            conn.sendall(encode(event.as_dict()))

    def _dispatch(self, conn, reader, lock, request: dict) -> bool:
        kind = request.get("type")
        if kind == "ping":
            self._send(conn, lock, Event("result", "pong", {
                "version": PROTOCOL_VERSION, "pid": os.getpid(),
                "uptime_s": round(time.time() - self.started, 1)}))
        elif kind == "status":
            self._send(conn, lock, Event("result", "status", {
                "version": PROTOCOL_VERSION, "pid": os.getpid(),
                "backend": self.cfg.backend, "model": self.cfg.model,
                "endpoint": self.cfg.endpoint_name,
                "plugins": self.registry.names(),
                "sessions": len(self.store.list_sessions()),
                "uptime_s": round(time.time() - self.started, 1)}))
        elif kind == "plugins":
            # Qualified model-callable tools (built-ins + MCP); MCP
            # servers start for discovery here and shut down after.
            from ..agent import _private_context_allowed
            from ..tools import build_registry
            registry = build_registry(self.cfg)
            try:
                specs = registry.specs(
                    self.cfg,
                    _private_context_allowed(self.cfg, self.cfg.backend))
                tools = [{"name": s.name, "provider": s.provider,
                          "risk": s.risk.value,
                          "description": s.description} for s in specs]
                errors = list(registry.errors)
            finally:
                registry.close()
            self._send(conn, lock, Event("result", "plugins", {
                "plugins": self.registry.names(),
                "mcp_servers": sorted(self.cfg.mcp_servers),
                "tools": tools, "tool_errors": errors}))
        elif kind == "prompt":
            self._prompt(conn, reader, lock, request)
        elif kind == "shutdown":
            self._audit("shutdown_requested")
            self._send(conn, lock, Event("result", "shutting down"))
            self.stop()
            return False
        else:
            self._send(conn, lock, Event(
                "error", f"unknown request type: {kind!r}"))
        return True

    def _prompt(self, conn, reader, lock, request: dict) -> None:
        prompt = str(request.get("prompt", ""))
        targets = [Path(t) for t in request.get("targets", [])]
        flags = request.get("flags", {}) or {}
        cfg = replace(self.cfg,
                      auto_approve=bool(flags.get("auto_approve", False)),
                      think=bool(flags.get("think", self.cfg.think)),
                      stream=bool(flags.get("stream", self.cfg.stream)),
                      max_steps=int(flags.get("max_steps",
                                              self.cfg.max_steps)))
        session = self.store.load_or_create(request.get("session_id"))
        sink = _ConnectionSink(conn, lock)
        out = Output(verbose=bool(flags.get("verbose", False)),
                     sink=sink, quiet=True, color=False)

        def input_fn(question: str) -> str:
            sink.emit(Event("approval_input", question))
            line = reader.readline()
            if not line:
                return "n"
            try:
                decision = str(decode(line).get("decision", "n"))
            except (ValueError, UnicodeDecodeError):
                decision = "n"
            self._audit("approval", session=session.id,
                        decision=decision[:20])
            return decision

        with self._prompt_lock:
            self._audit("prompt", session=session.id, prompt=prompt[:200],
                        targets=[str(t) for t in targets])
            try:
                metrics = run_prompt(
                    prompt, targets, cfg, out, session,
                    dry_run=bool(flags.get("dry_run", False)),
                    input_fn=input_fn, backend=self.backend)
                code = 0 if metrics.failed == 0 else 1
            except Exception as exc:  # noqa: BLE001 -- never kill the daemon on a prompt
                out.error(f"{type(exc).__name__}: {exc}")
                metrics, code = None, 1
            self.store.save(session)
        sink.emit(Event("done", "", {
            "code": code, "session_id": session.id,
            "metrics": metrics.as_dict() if metrics else {}}))
