"""Minimal local JSON session store (Slice 1+2).

Persists sessions under ``~/.local/share/aia/sessions/<id>.json``: turn
history, named working sets (``@last``, ``@set1``) and an audit log, so
multi-turn inspect-then-act works in the CLI. The daemon (Slice 3) will
replace this with the shared session store; the file format is versioned
(``v: 1``) so it can migrate.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass
class Session:
    id: str
    created: str = ""
    turns: list[dict[str, Any]] = field(default_factory=list)
    sets: dict[str, list[str]] = field(default_factory=dict)
    audit: list[dict[str, Any]] = field(default_factory=list)

    def set_working_set(self, name: str, paths: list[str]) -> None:
        key = name.lstrip("@")
        self.sets[key] = sorted(set(paths))
        self.sets["last"] = self.sets[key]

    def get_working_set(self, name: str) -> list[str]:
        return list(self.sets.get(name.lstrip("@"), []))


class SessionStore:
    def __init__(self, base_dir: str | Path | None = None):
        from .config import default_data_dir
        self.base_dir = Path(base_dir) if base_dir else default_data_dir() / "sessions"
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, session_id: str) -> Path:
        safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
        return self.base_dir / f"{safe}.json"

    def create(self) -> Session:
        session = Session(id=uuid.uuid4().hex[:12],
                          created=datetime.now(timezone.utc).isoformat())
        self.save(session)
        return session

    def load(self, session_id: str) -> Session:
        path = self._path(session_id)
        if not path.is_file():
            raise FileNotFoundError(f"no such session: {session_id!r}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return Session(id=data["id"], created=data.get("created", ""),
                       turns=data.get("turns", []), sets=data.get("sets", {}),
                       audit=data.get("audit", []))

    def load_or_create(self, session_id: str | None) -> Session:
        if session_id:
            try:
                return self.load(session_id)
            except FileNotFoundError:
                # Honour the requested id: daemon frontends share a
                # conversation by naming it.
                session = Session(
                    id=session_id,
                    created=datetime.now(timezone.utc).isoformat())
                self.save(session)
                return session
        return self.create()

    def save(self, session: Session) -> None:
        data = {"v": 1, "id": session.id, "created": session.created,
                "turns": session.turns, "sets": session.sets,
                "audit": session.audit}
        self._path(session.id).write_text(json.dumps(data, indent=2),
                                          encoding="utf-8")

    def audit(self, session: Session, event: str, **fields: Any) -> None:
        session.audit.append({"ts": datetime.now(timezone.utc).isoformat(),
                              "event": event, **fields})
        self.save(session)

    def list_sessions(self) -> list[str]:
        return sorted(p.stem for p in self.base_dir.glob("*.json"))
