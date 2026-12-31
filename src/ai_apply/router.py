"""Smart-LLM router: classify intent, pick an endpoint/backend.

The selected default endpoint (local unless David switched it) takes
routine work. Complex tasks go to the configured specialist only
when it is enabled and, if remote, network_llm allows it -- standby
endpoints are never auto-routed to and nothing silently falls back
to a remote endpoint. Explicit --endpoint/--backend/--model wins.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Config
from .lib.endpoint import is_loopback_url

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
        ep = cfg.endpoint_for(backend_override)
        model = model_override or (ep.model if ep else "") or cfg.model
        return Route(backend_override, model,
                     f"explicit --endpoint {backend_override}", True)
    if model_override:
        return Route(cfg.backend, model_override,
                     f"explicit --model {model_override}", True)
    specialist = cfg.specialist_backend
    if specialist and (COMPLEX_HINTS.search(prompt)
                       or len(prompt) > LONG_TASK):
        ep = cfg.endpoint_for(specialist)
        auto_ok = ep is None or (
            ep.enabled and (is_loopback_url(ep.base_url)
                            or cfg.has_permission("network_llm")))
        if auto_ok:
            model = cfg.specialist_model or (ep.model if ep else "") \
                or cfg.model
            return Route(specialist, model,
                         "complex task -> specialist endpoint", True)
    if LOCAL_HINTS.search(prompt):
        return Route(cfg.backend or "ollama_local", cfg.model,
                     f"routine task -> {cfg.endpoint_name} endpoint",
                     True)
    return Route(cfg.backend or "ollama_local", cfg.model,
                 f"default endpoint {cfg.endpoint_name}", True)


def route_local_only(prompt: str) -> bool:
    """True for tasks that can run with no LLM at all (list/search/count)."""
    text = prompt.strip().lower()
    return bool(re.match(r"^(list|find|search|count|show)\b", text))
