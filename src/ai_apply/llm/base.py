"""LLM backend contract. All backends (local and future remote) implement it."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterator


class OllamaUnavailable(RuntimeError):
    """Ollama is not reachable on localhost. Non-LLM work still works."""


class ModelNotFoundError(RuntimeError):
    """Ollama is up, but the requested model is not pulled.

    Kept separate from OllamaUnavailable on purpose: a missing model used
    to be misreported as "Ollama is not reachable", which sent the user
    chasing the server when the fix was just `ollama pull <model>`.
    """


class BackendNotConfigured(RuntimeError):
    """A stub / remote backend was selected but is not configured."""


class ToolsUnsupportedError(RuntimeError):
    """The backend/model cannot do tool calling. The agent loop falls
    back to the JSON-plan path instead of failing the prompt."""


@dataclass
class ModelInfo:
    name: str
    context_window: int = 8192
    supports_tools: bool = False
    strengths: list[str] = field(default_factory=list)
    cost_tier: str = "local"
    is_local: bool = True


@dataclass
class LLMMessage:
    role: str  # system | user | assistant | tool
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_name: str = ""  # for role="tool": which tool produced this


class LLMBackend(ABC):
    name: str = "base"
    is_local: bool = True
    supports_tools: bool = False  # chat_with_tools is real, not a fallback

    @abstractmethod
    def list_models(self) -> list[ModelInfo]:
        ...

    @abstractmethod
    def generate(self, prompt: str, model: str | None = None, **kwargs: Any) -> str:
        ...

    @abstractmethod
    def stream(self, prompt: str, model: str | None = None,
               **kwargs: Any) -> Iterator[str]:
        ...

    def chat_with_tools(self, messages: list[LLMMessage],
                        tools: list[dict[str, Any]],
                        model: str | None = None,
                        **kwargs: Any) -> LLMMessage:
        """Default: no tool calling. Raises ToolsUnsupportedError so
        the agent loop falls back to the JSON-plan path cleanly."""
        raise ToolsUnsupportedError(
            f"backend {self.name!r} does not support tool calling")
