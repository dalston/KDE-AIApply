"""LLM backends. ``ollama_local`` is implemented; the rest are typed stubs."""
from .base import LLMBackend, ModelInfo, OllamaUnavailable
from .ollama_local import OllamaLocalBackend
from .stubs import GeminiBackend, GrokBackend, OllamaRemoteBackend, OpenAIBackend

__all__ = [
    "LLMBackend", "ModelInfo", "OllamaUnavailable", "OllamaLocalBackend",
    "OllamaRemoteBackend", "OpenAIBackend", "GeminiBackend", "GrokBackend",
]
