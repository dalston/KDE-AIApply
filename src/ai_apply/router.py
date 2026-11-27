"""Smart-LLM router: classify intent, pick a backend, fall back to local.

Routine / local / privacy-sensitive tasks go to ollama_local. Complex
multi-file generation, deep architecture, or long-document synthesis go to
the configured specialist backend when one is enabled; otherwise local.
Explicit --model / --backend always wins. If the specialist is a stub or
unreachable, fall back to ollama_local (never fail the run for routing).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Config

LOCAL_HINTS = re.compile(
    r"\b(list|find|search|show|count|grep|rename|move|copy|delete|trash|"
    r"organise|organize|sort|inspect|summarise|summarize|read|open)\b", re.I)
COMPLEX_HINTS = re.compile(
    r"\b(architect|architecture|refactor|multi-?file|deep|synthesis|"
    r"synthesise|synthesize|long document|design a system|analyse|analyze)\b", re.I)
LONG_TASK = 400  # characters: long prompts lean specialist, if configured


@dataclass
class Route:
    backend: str
    model: str
    reason: str
    requires_llm: bool = True


def route(prompt: str, cfg: Config,
          backend_override: str | None = None,
          model_override: str | None = None) -> Route:
    if backend_override:
        return Route(backend_override, model_override or cfg.model,
                     f"explicit --backend {backend_override}", True)
    if model_override:
        return Route(cfg.backend, model_override,
                     f"explicit --model {model_override}", True)
    specialist = cfg.specialist_backend
    if specialist and (COMPLEX_HINTS.search(prompt) or len(prompt) > LONG_TASK):
        return Route(specialist, cfg.specialist_model or cfg.model,
                     "complex task -> specialist backend", True)
    if LOCAL_HINTS.search(prompt):
        return Route("ollama_local", cfg.model, "routine/local task -> local LLM", True)
    return Route(cfg.backend or "ollama_local", cfg.model,
                 "default backend", True)


def route_local_only(prompt: str) -> bool:
    """True for tasks that can run with no LLM at all (list/search/count)."""
    text = prompt.strip().lower()
    return bool(re.match(r"^(list|find|search|count|show)\b", text))
