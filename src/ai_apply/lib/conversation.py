"""Conversation context: recent turns, budgeted, for follow-ups.

A turn is {"prompt": ..., "reply": ..., "code": ...} on the Session.
render_context() turns the last few into a prompt block so "now
change that account name" works in the shell and across --resume.
"""
from __future__ import annotations

from typing import Any

MAX_TURNS = 6
MAX_CHARS = 3000


def record_turn(session: Any, prompt: str, reply: str = "",
                code: int | None = None) -> None:
    turn: dict[str, Any] = {"prompt": prompt[:1000]}
    if reply:
        turn["reply"] = reply[:2000]
    if code is not None:
        turn["code"] = code
    session.turns.append(turn)
    del session.turns[:-50]  # keep the file small; context uses last few


def render_context(session: Any, max_turns: int = MAX_TURNS,
                   max_chars: int = MAX_CHARS) -> str:
    turns = [t for t in getattr(session, "turns", [])
             if t.get("prompt")][-max_turns:]
    if not turns:
        return ""
    lines = ["--- conversation so far (most recent last) ---"]
    for turn in turns:
        lines.append(f"User: {turn['prompt']}")
        if turn.get("reply"):
            lines.append(f"aia: {turn['reply']}")
    block = "\n".join(lines)
    if len(block) > max_chars:  # drop oldest first
        block = block[-max_chars:]
        block = block[block.find("\n") + 1:]
    return "\n" + block + "\n"
