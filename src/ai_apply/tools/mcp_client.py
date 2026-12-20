"""MCP stdio client: JSON-RPC 2.0 over a child process, stdlib only.

Speaks the Model Context Protocol lifecycle aia needs and no more:
``initialize`` -> ``notifications/initialized`` -> ``tools/list``
(paginated) -> ``tools/call``. Newline-delimited JSON on stdin/stdout,
exactly as the MCP stdio transport specifies; stderr is drained into a
small tail buffer so a chatty server cannot deadlock on a full pipe,
and the tail rides along in error messages.

No dependency on the official ``mcp`` SDK: the surface above is ~200
lines of stdlib, keeps the zero-dependency install, and is trivially
fakeable in tests (see tests/fixtures/fake_mcp_server.py). Revisit if
aia ever needs resources/prompts/sampling or HTTP transports.

Threading: one reader thread per stream feeding a queue; requests are
serialised with a lock (aia calls tools one at a time, behind the
approval gate). Every request has a timeout; a hung server raises
McpError and is killed on close(), never wedging the agent loop.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any

from ..config import McpServerConfig

PROTOCOL_VERSION = "2024-11-05"
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class McpError(RuntimeError):
    """MCP server failed to start, speak, or answer in time."""


def _expand_env(env: dict[str, str]) -> dict[str, str]:
    """${VAR} references resolve from the process environment, so
    secrets live in the environment, not in config.toml."""
    return {k: _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), v)
            for k, v in env.items()}


class McpStdioClient:
    def __init__(self, server: McpServerConfig):
        self.server = server
        self._proc: subprocess.Popen | None = None
        self._inbox: queue.Queue = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._lock = threading.Lock()
        self._next_id = 0
        self.server_info: dict[str, Any] = {}

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        if self._proc is not None:
            return
        if not self.server.argv:
            raise McpError(
                f"MCP server {self.server.name!r} has no command; set "
                f"command = [...] in [mcp.servers.{self.server.name}]")
        env = {**os.environ, **_expand_env(self.server.env)}
        cwd = str(Path(self.server.cwd).expanduser()) if self.server.cwd \
            else None
        try:
            self._proc = subprocess.Popen(
                self.server.argv, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, bufsize=1, env=env, cwd=cwd)
        except OSError as exc:
            raise McpError(
                f"MCP server {self.server.name!r} failed to start "
                f"({self.server.argv[0]}): {exc}") from exc
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        try:
            result = self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "aia", "version": "0.1.0"}})
            self.server_info = result.get("serverInfo", {}) or {}
            self._notify("notifications/initialized", {})
        except McpError:
            self.close()
            raise

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001 -- shutdown must not raise
            try:
                proc.kill()
            except Exception:  # noqa: BLE001, S110
                pass

    # -- plumbing -------------------------------------------------------
    def _read_stdout(self) -> None:
        assert self._proc and self._proc.stdout
        for line in self._proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._inbox.put(json.loads(line))
            except json.JSONDecodeError:
                continue  # server banner/noise on stdout: not our reply
        self._inbox.put(None)  # EOF sentinel

    def _read_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        for line in self._proc.stderr:
            self._stderr_tail.append(line.rstrip())

    def _send(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None \
                or self._proc.poll() is not None:
            raise McpError(self._failure("is not running"))
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise McpError(self._failure(f"write failed: {exc}")) from exc

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _failure(self, what: str) -> str:
        tail = "; ".join(list(self._stderr_tail)[-3:])
        return (f"MCP server {self.server.name!r} {what}"
                + (f" (stderr: {tail})" if tail else ""))

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            self._send({"jsonrpc": "2.0", "id": request_id,
                        "method": method, "params": params})
            timeout = self.server.timeout_seconds
            while True:
                try:
                    message = self._inbox.get(timeout=timeout)
                except queue.Empty:
                    raise McpError(self._failure(
                        f"did not answer {method} within {timeout}s")) \
                        from None
                if message is None:
                    raise McpError(self._failure(
                        f"exited while answering {method}"))
                if message.get("id") != request_id:
                    continue  # notification / unrelated reply
                if "error" in message:
                    error = message["error"] or {}
                    raise McpError(
                        f"MCP server {self.server.name!r} {method} error "
                        f"{error.get('code', '')}: "
                        f"{error.get('message', 'unknown error')}")
                result = message.get("result")
                return result if isinstance(result, dict) else {}

    # -- MCP surface ----------------------------------------------------
    def list_tools(self) -> list[dict[str, Any]]:
        """All tools, following nextCursor pagination."""
        self.start()
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            result = self._request("tools/list", params)
            tools.extend(result.get("tools", []) or [])
            cursor = result.get("nextCursor")
            if not cursor:
                return tools

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.start()
        return self._request("tools/call",
                             {"name": name, "arguments": args})
