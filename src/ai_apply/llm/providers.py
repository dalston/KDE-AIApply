"""Endpoint provider registry: how endpoint types plug into the core.

An endpoint *type* (``ollama``, ``openai``, or a plugin's own) maps
to a factory ``(cfg, endpoint) -> LLMBackend``. Built-ins register
here; third-party packages can register more two ways:

1. In-process: ``register_endpoint_provider("mytype", factory)``
   (tests, embeddings, future GUI/daemon hosts).
2. Installed package entry point, group ``aia.endpoint_providers``::

       [project.entry-points."aia.endpoint_providers"]
       mytype = "my_package.aia_provider:make_backend"

   Entry points are loaded lazily, only when an endpoint actually
   names that type -- installing a package never runs its code
   until David configures an endpoint of that type. An entry point
   is code David chose to install; treat it like an MCP server
   command in config: trusted, but never auto-discovered/enabled.

The core never branches on endpoint type outside this registry:
routing, privacy (loopback parsing), the network_llm gate, tool
loop, and frontends all work off EndpointConfig + LLMBackend.
Guide with a worked example: docs/plugin-hooks.md.
"""
from __future__ import annotations

from collections.abc import Callable
from importlib import metadata

from ..config import Config
from ..lib.endpoints import EndpointConfig
from .base import LLMBackend

EndpointFactory = Callable[[Config, EndpointConfig], LLMBackend]

ENTRY_POINT_GROUP = "aia.endpoint_providers"

_providers: dict[str, EndpointFactory] = {}
_entry_point_errors: dict[str, str] = {}


def register_endpoint_provider(type_name: str,
                               factory: EndpointFactory) -> None:
    """Register (or replace) the factory for an endpoint type."""
    _providers[type_name.strip().lower()] = factory


def endpoint_provider_types() -> list[str]:
    """Registered types plus entry-point types (not yet loaded)."""
    names = set(_providers)
    try:
        names.update(ep.name for ep in
                     metadata.entry_points(group=ENTRY_POINT_GROUP))
    except Exception:  # noqa: BLE001,S110 -- discovery must never break CLI
        pass
    return sorted(names)


def _load_entry_point(type_name: str) -> EndpointFactory | None:
    try:
        eps = metadata.entry_points(group=ENTRY_POINT_GROUP)
    except Exception:  # noqa: BLE001
        return None
    for ep in eps:
        if ep.name != type_name:
            continue
        try:
            factory = ep.load()
        except Exception as exc:  # noqa: BLE001 -- report, don't crash
            _entry_point_errors[type_name] = f"{type(exc).__name__}: {exc}"
            return None
        register_endpoint_provider(type_name, factory)
        return factory
    return None


def make_backend(cfg: Config, endpoint: EndpointConfig) -> LLMBackend:
    """Instantiate the backend for an endpoint via its provider."""
    factory = _providers.get(endpoint.type) or _load_entry_point(
        endpoint.type)
    if factory is None:
        detail = _entry_point_errors.get(endpoint.type, "")
        raise ValueError(
            f"unknown endpoint type {endpoint.type!r} for endpoint "
            f"{endpoint.name!r} (have: {endpoint_provider_types()})"
            + (f"; entry point failed to load: {detail}" if detail
               else "; install a provider package or use "
                    "type = \"ollama\" / \"openai\""))
    return factory(cfg, endpoint)


def _register_builtins() -> None:
    from .ollama_local import OllamaLocalBackend
    from .openai_compat import OpenAICompatBackend
    register_endpoint_provider(
        "ollama", lambda cfg, ep: OllamaLocalBackend(cfg, ep))
    register_endpoint_provider(
        "openai", lambda cfg, ep: OpenAICompatBackend(cfg, ep))


_register_builtins()
