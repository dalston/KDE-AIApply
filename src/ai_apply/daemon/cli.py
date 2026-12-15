"""aiad entry point + `aia daemon` subcommands."""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from .client import DaemonClient, DaemonUnavailable
from .protocol import socket_path
from .server import DaemonServer

UNIT = """[Unit]
Description=AI Apply daemon (aiad) -- shared aia session/approval service
After=network.target

[Service]
ExecStart={python} -m ai_apply.daemon
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aiad")
    parser.add_argument("--socket", type=Path, default=None)
    args = parser.parse_args(argv)
    DaemonServer(path=args.socket).serve_forever()
    return 0


def daemon_command(action: str) -> int:
    client = DaemonClient()
    if action == "status":
        try:
            event = client.status()
        except DaemonUnavailable as exc:
            print(f"[INFO] {exc}")
            return 1
        f = event.fields
        print(f"[OK] aiad pid={f.get('pid')} version={f.get('version')} "
              f"uptime={f.get('uptime_s')}s backend={f.get('backend')} "
              f"model={f.get('model')}")
        print(f"  plugins: {', '.join(f.get('plugins', []))}")
        print(f"  sessions: {f.get('sessions')}  socket: {socket_path()}")
        return 0
    if action == "start":
        try:
            client.ping()
            print("[INFO] aiad already running")
            return 0
        except DaemonUnavailable:
            pass
        subprocess.Popen([sys.executable, "-m", "ai_apply.daemon"],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            try:
                client.ping()
                print(f"[OK] aiad started ({socket_path()})")
                return 0
            except DaemonUnavailable:
                time.sleep(0.1)
        print("[ERROR] aiad did not come up; run `aiad` in a terminal "
              "to see why", file=sys.stderr)
        return 1
    if action == "stop":
        try:
            client.shutdown()
            print("[OK] aiad stopping")
            return 0
        except DaemonUnavailable as exc:
            print(f"[INFO] {exc}")
            return 1
    if action == "install-unit":
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / "aiad.service"
        unit.write_text(UNIT.format(python=sys.executable),
                        encoding="utf-8")
        print(f"[OK] wrote {unit}")
        print("  enable it: systemctl --user enable --now aiad")
        return 0
    print(f"[ERROR] unknown daemon action: {action}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
