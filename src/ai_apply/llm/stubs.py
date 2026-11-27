"""Typed stubs for future remote backends. Local-only for now.

These exist so config blocks, the router and the backend loader have a
real interface to target. They raise BackendNotConfigured (no API keys are
read, stored or sent) until a later slice implements them. The router falls
back to ollama_local when a stub is selected but unavailable.
"""
from __future__ import annotations

import os
from typing import Any, Iterator

from ..config import Config
from .base import BackendNotConfigured, LLMBackend, ModelInfo


class _StubBackend(LLMBackend):
    name = "stub"
    is_local = False
    _env_var = ""
    _label = "remote backend"

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _raise(self) -> None:
        raise BackendNotConfigured(
            f"{self._label} ({self.name}) is not implemented yet. "
            f"It is a typed stub for a future slice; set it up via config "
            f"and env {self._env_var or '(none)'} when implemented. "
            "Falling back to ollama_local.")

    def list_models(self) -> list[ModelInfo]:
        self._raise()
        return []

    def generate(self, prompt: str, model: str | None = None, **kwargs: Any) -> str:
        self._raise()
        return ""

    def stream(self, prompt: str, model: str | None = None,
               **kwargs: Any) -> Iterator[str]:
        self._raise()
        yield from ()


class OllamaRemoteBackend(_StubBackend):
    """Remote / LAN Ollama host. Future: base URL, TLS, bearer auth."""
    name = "ollama_remote"
    _env_var = "AIA_REMOTE_OLLAMA_TOKEN"
    _label = "Remote Ollama"

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.base_url = str(cfg.raw.get("llm", {}).get("remote_ollama", {})
                            .get("base_url", ""))


class OpenAIBackend(_StubBackend):
    name = "openai"
    _env_var = "OPENAI_API_KEY"
    _label = "OpenAI"


class GeminiBackend(_StubBackend):
    name = "gemini"
    _env_var = "GEMINI_API_KEY"
    _label = "Google Gemini"


class GrokBackend(_StubBackend):
    name = "grok"
    _env_var = "GROK_API_KEY"
    _label = "xAI Grok"


def load_backend(name: str, cfg: Config) -> LLMBackend:
    """Backend loader: new backends are added here / via config, no core change."""
    from .ollama_local import OllamaLocalBackend
    mapping: dict[str, type[LLMBackend]] = {
        "ollama_local": OllamaLocalBackend,
        "ollama_remote": OllamaRemoteBackend,
        "openai": OpenAIBackend,
        "gemini": GeminiBackend,
        "grok": GrokBackend,
    }
    if name not in mapping:
        raise ValueError(f"unknown backend: {name!r} (have: {sorted(mapping)})")
    return mapping[name](cfg)


def backend_api_key_present(name: str) -> bool:
    env = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY",
           "grok": "GROK_API_KEY", "ollama_remote": "AIA_REMOTE_OLLAMA_TOKEN"}
    return bool(os.environ.get(env.get(name, ""), ""))
