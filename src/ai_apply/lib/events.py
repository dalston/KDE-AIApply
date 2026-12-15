"""Events: the one vocabulary every frontend speaks.

Agent/executor emit Events; CLI renders them as badges, the daemon
serialises them as JSON lines, a future GUI binds them to widgets.
An EventSink is anything with emit(event).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class Event:
    kind: str  # ok|info|warn|error|verbose|line|token|approval|summary|done
    text: str = ""
    fields: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "text": self.text,
                "fields": self.fields, "ts": self.ts}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Event":
        return cls(kind=str(data.get("kind", "info")),
                   text=str(data.get("text", "")),
                   fields=dict(data.get("fields", {})),
                   ts=float(data.get("ts", time.time())))


class EventSink(Protocol):
    def emit(self, event: Event) -> None: ...


class ListSink:
    """Collects events (tests, daemon audit, GUI history)."""

    def __init__(self) -> None:
        self.events: list[Event] = []

    def emit(self, event: Event) -> None:
        self.events.append(event)
