"""Streaming generation with graceful fallback.

stream_or_generate() yields text chunks from backend.stream() when
streaming is enabled and supported; otherwise one chunk from
generate(). Callers print chunks as they arrive and join for the
full text -- answer/write modes feel alive instead of silent.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any


def stream_or_generate(backend: Any, prompt: str, *, model: str | None,
                       think: bool, enabled: bool = True,
                       on_chunk: Callable[[str], None] | None = None) -> str:
    """Generate text, streaming chunks to on_chunk; return full text."""
    chunks: list[str] = []
    stream = getattr(backend, "stream", None)
    if enabled and callable(stream):
        try:
            iterator: Iterator[str] = stream(prompt, model=model,
                                             think=think)
            for chunk in iterator:
                if chunk:
                    chunks.append(chunk)
                    if on_chunk:
                        on_chunk(chunk)
            if chunks:
                return "".join(chunks)
        except TypeError:
            chunks.clear()  # backend stream() signature mismatch: fall back
    text = backend.generate(prompt, model=model, think=think)
    if on_chunk and text:
        on_chunk(text)
    return text
