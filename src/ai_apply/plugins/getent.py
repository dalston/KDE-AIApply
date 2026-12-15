"""getent plugin (Slice 3): structured Linux NSS lookups.

Queries passwd, group, hosts, services, protocols and networks through
the system ``getent`` binary, so NSS sources beyond local files (SSSD,
LDAP, systemd) are honoured. Results are parsed into dicts, never raw
colon lines, for UID/GID and ownership validation before chown/chmod.

``shadow``/``gshadow`` are refused outright: password hashes have no
place in an assistant's output, whatever the permissions say.
The runner/which lookup are injectable for tests.
"""
from __future__ import annotations

import os
import pwd
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

from ..config import Config
from .base import Plugin, RiskLevel, ToolDef

DATABASES = ("passwd", "group", "hosts", "services", "protocols", "networks")
_REFUSED = ("shadow", "gshadow")


def _parse(database: str, line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line:
        return None
    if database in ("passwd", "group"):
        parts = line.split(":")
        if database == "passwd" and len(parts) >= 7:
            return {"name": parts[0], "uid": int(parts[2]),
                    "gid": int(parts[3]), "gecos": parts[4],
                    "home": parts[5], "shell": parts[6]}
        if database == "group" and len(parts) >= 4:
            return {"name": parts[0], "gid": int(parts[2]),
                    "members": [m for m in parts[3].split(",") if m]}
        return {"raw": line}
    fields = line.split()
    if database == "hosts":
        return {"address": fields[0], "names": fields[1:]}
    if database == "services":
        port, _, protocol = fields[1].partition("/") if len(fields) > 1 else ("", "", "")
        return {"name": fields[0], "port": int(port) if port.isdigit() else port,
                "protocol": protocol, "aliases": fields[2:]}
    if database == "protocols":
        return {"name": fields[0],
                "number": int(fields[1]) if len(fields) > 1 and fields[1].isdigit()
                else None, "aliases": fields[2:]}
    if database == "networks":
        return {"name": fields[0],
                "address": fields[1] if len(fields) > 1 else "",
                "aliases": fields[2:]}
    return {"raw": line}


class GetentPlugin(Plugin):
    def __init__(self, runner: Callable | None = None,
                 which: Callable[[str], str | None] | None = None) -> None:
        super().__init__(
            name="getent", version="0.2.0", risk_level=RiskLevel.READ,
            permissions_required=["system_lookup"],
            tools=[
                ToolDef("lookup", "NSS lookup: database + optional key",
                        {"database": "str", "key": "str"}),
                ToolDef("user", "passwd entry by name or uid", {"key": "str"}),
                ToolDef("group", "group entry by name or gid", {"key": "str"}),
                ToolDef("whoami", "Current user + groups", {}),
            ])
        self._run = runner or subprocess.run
        self._which = which or shutil.which

    def lookup(self, cfg: Config, database: str,
               key: str | None = None) -> list[dict[str, Any]]:
        """All entries, or the one matching ``key``; [] when not found."""
        self.check_permission(cfg, "system_lookup")
        database = database.strip().lower()
        if database in _REFUSED:
            raise PermissionError(
                f"{database} is never exposed by aia (password hashes)")
        if database not in DATABASES:
            raise ValueError(f"unknown database {database!r}; "
                             f"choose from {', '.join(DATABASES)}")
        if key is not None and (not key or key.startswith("-")
                                or any(c.isspace() for c in key)):
            raise ValueError(f"invalid lookup key: {key!r}")
        binary = self._which("getent")
        if not binary:
            raise RuntimeError("getent not found; install glibc utilities")
        cmd = [binary, database] + ([key] if key else [])
        proc = self._run(cmd, capture_output=True, text=True, timeout=10)
        if proc.returncode == 2:  # getent: key not found
            return []
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            raise RuntimeError(
                f"getent {database} failed: "
                f"{detail[0] if detail else proc.returncode}")
        return [entry for line in proc.stdout.splitlines()
                if (entry := _parse(database, line))]

    def user(self, cfg: Config, key: str) -> dict[str, Any] | None:
        hits = self.lookup(cfg, "passwd", key)
        return hits[0] if hits else None

    def group(self, cfg: Config, key: str) -> dict[str, Any] | None:
        hits = self.lookup(cfg, "group", key)
        return hits[0] if hits else None

    def whoami(self, cfg: Config) -> dict[str, Any]:
        self.check_permission(cfg, "system_lookup")
        entry = pwd.getpwuid(os.getuid())
        groups = []
        for gid in sorted({entry.pw_gid, *os.getgroups()}):
            found = self.group(cfg, str(gid))
            groups.append(found["name"] if found else str(gid))
        return {"name": entry.pw_name, "uid": entry.pw_uid,
                "gid": entry.pw_gid, "home": entry.pw_dir,
                "shell": entry.pw_shell, "groups": groups}

    def execute(self, tool_name: str, args: dict, context: dict):
        cfg = context["config"]
        if tool_name == "lookup":
            return self.lookup(cfg, args["database"], args.get("key"))
        if tool_name == "user":
            return self.user(cfg, str(args["key"]))
        if tool_name == "group":
            return self.group(cfg, str(args["key"]))
        if tool_name == "whoami":
            return self.whoami(cfg)
        raise ValueError(f"unknown getent tool: {tool_name!r}")
