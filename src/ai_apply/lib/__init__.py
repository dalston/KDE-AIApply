"""Shared libraries: small, single-purpose, frontend-agnostic.

CLI, shell, daemon, and future GUI/Plasmoid frontends all build on
these instead of reaching into each other. See ARCHITECTURE.md.
"""
from .conversation import record_turn, render_context
from .events import Event, EventSink, ListSink
from .streaming import stream_or_generate

__all__ = ["Event", "EventSink", "ListSink", "record_turn",
           "render_context", "stream_or_generate"]
