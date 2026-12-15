"""aiad: the shared daemon (Slice 3 rest).

One daemon, many frontends (CLI, shell, future GUI/Plasmoid/Dolphin)
sharing session state, plugin registry, approval queue and event
stream. Transport: Unix socket, JSON lines, same-user only (0600).
See ARCHITECTURE.md for the protocol and how to add a frontend.
"""
from .client import DaemonClient, DaemonUnavailable
from .protocol import PROTOCOL_VERSION, socket_path
from .server import DaemonServer

__all__ = [
           "PROTOCOL_VERSION",
           "DaemonClient",
           "DaemonServer",
           "DaemonUnavailable",
           "socket_path",
]
