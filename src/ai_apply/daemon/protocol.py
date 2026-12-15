"""aiad wire protocol: JSON lines over a Unix socket, version 1.

Client -> daemon, one JSON object per line:
  {"type": "ping"}
  {"type": "status"}
  {"type": "plugins"}
  {"type": "prompt", "prompt": "...", "targets": ["/path", ...],
   "session_id": "abc" (optional; shared conversation),
   "flags": {"auto_approve": false, "dry_run": false,
             "think": false, "stream": true, "max_steps": 5}}
  {"type": "approval", "decision": "y"}   (only while a prompt waits)
  {"type": "shutdown"}

Daemon -> client: Event dicts (lib.events) while a prompt runs,
{"kind": "approval_input", "text": "..."} when the approval gate
needs the user, then a final {"kind": "done", "fields": {...}}.
Single-shot requests get one {"kind": "result", "fields": {...}}.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 1


def socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "aia" / "aiad.sock"
    from ..config import default_data_dir
    return default_data_dir() / "aiad.sock"


def encode(message: dict[str, Any]) -> bytes:
    return (json.dumps(message) + "\n").encode("utf-8")


def decode(line: bytes) -> dict[str, Any]:
    return json.loads(line.decode("utf-8"))
