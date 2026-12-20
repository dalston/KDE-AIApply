"""Endpoint privacy: is this URL actually on this machine?

The invariant (Dec 20, 2026, after Steve Alston spotted the hole):
automatic private context -- vault/notes excerpts, clipboard contents --
may only be sent to a model endpoint that is *loopback*, whatever the
backend is named. ``ollama_local`` pointed at a Tailscale/LAN host is
remote, and a backend called anything else pointed at 127.0.0.1 is
local. Names lie; the parsed host does not.

Fail closed: anything unparseable, scheme-less, or host-less is remote.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

_LOOPBACK_NAMES = {"localhost"}


def is_loopback_url(url: str | None) -> bool:
    """True only for http(s) URLs whose host is loopback.

    Accepts ``localhost`` (and ``*.localhost``), the whole 127.0.0.0/8
    range, and IPv6 ``::1``. Everything else -- LAN, Tailscale
    (100.64.0.0/10, ``*.ts.net``), public hosts, bare hostnames,
    unparseable input -- is False.
    """
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        host = parsed.hostname
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not host:
        return False
    host = host.rstrip(".").lower()
    if host in _LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint_label(url: str | None) -> str:
    """Honest one-word label for verbose output: never claim local
    for a remote endpoint."""
    return "loopback" if is_loopback_url(url) else "remote"
