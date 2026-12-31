"""LLM backends + endpoint providers.

Named endpoints (local / z2 / custom Ollama or OpenAI-compatible)
resolve through providers.make_backend; gemini/grok/ollama_remote
remain typed stubs unless configured as endpoints. Plugin guide:
docs/plugin-hooks.md.
"""
from .base import LLMBackend, ModelInfo, OllamaUnavailable
from .ollama_local import OllamaLocalBackend
from .openai_compat import OpenAICompatBackend
from .providers import (
    endpoint_provider_types,
    make_backend,
    register_endpoint_provider,
)
from .stubs import GeminiBackend, GrokBackend, OllamaRemoteBackend, OpenAIBackend

__all__ = [
    "GeminiBackend",
    "GrokBackend",
    "LLMBackend",
    "ModelInfo",
    "OllamaLocalBackend",
    "OllamaRemoteBackend",
    "OllamaUnavailable",
    "OpenAIBackend",
    "OpenAICompatBackend",
    "endpoint_provider_types",
    "make_backend",
    "register_endpoint_provider",
]
