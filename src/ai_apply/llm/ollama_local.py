"""Production Ollama localhost backend (http://localhost:11434).

Stdlib only (urllib), so no extra dependency. Auto-discovers models via
``/api/tags``. Raises OllamaUnavailable with a plain actionable message
when Ollama is not running; callers must not crash the whole CLI for that.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterator

from ..config import Config
from .base import LLMBackend, LLMMessage, ModelInfo, OllamaUnavailable


def _request(url: str, payload: dict[str, Any] | None, timeout: int) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise OllamaUnavailable(
            "Ollama is not reachable on localhost:11434. "
            "Start it (systemctl --user start ollama, or `ollama serve`) "
            "and pull a model, e.g. `ollama pull qwen2.5:7b`. "
            "Non-LLM commands (list/search) still work.") from exc


class OllamaLocalBackend(LLMBackend):
    name = "ollama_local"
    is_local = True

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.base_url = cfg.base_url.rstrip("/")

    def list_models(self) -> list[ModelInfo]:
        data = _request(f"{self.base_url}/api/tags", None, self.cfg.timeout_seconds)
        return [ModelInfo(name=m.get("name", ""), is_local=True)
                for m in data.get("models", [])]

    def model_available(self, model: str) -> bool:
        try:
            return any(m.name == model for m in self.list_models())
        except OllamaUnavailable:
            return False

    def generate(self, prompt: str, model: str | None = None, **kwargs: Any) -> str:
        payload = {
            "model": model or self.cfg.model,
            "prompt": prompt,
            "stream": False,
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_size},
        }
        data = _request(f"{self.base_url}/api/generate", payload,
                        self.cfg.timeout_seconds)
        return str(data.get("response", ""))

    def stream(self, prompt: str, model: str | None = None,
               **kwargs: Any) -> Iterator[str]:
        payload = {
            "model": model or self.cfg.model,
            "prompt": prompt,
            "stream": True,
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_size},
        }
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            f"{self.base_url}/api/generate", data=data,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.timeout_seconds) as resp:
                for line in resp:
                    if not line.strip():
                        continue
                    chunk = json.loads(line.decode("utf-8"))
                    if text := chunk.get("response"):
                        yield text
        except urllib.error.URLError as exc:
            raise OllamaUnavailable(
                "Ollama is not reachable on localhost:11434.") from exc

    def chat_with_tools(self, messages: list[LLMMessage],
                        tools: list[dict[str, Any]],
                        model: str | None = None) -> LLMMessage:
        payload = {
            "model": model or self.cfg.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "tools": tools,
            "stream": False,
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_size},
        }
        data = _request(f"{self.base_url}/api/chat", payload,
                        self.cfg.timeout_seconds)
        msg = data.get("message", {})
        return LLMMessage(role="assistant", content=str(msg.get("content", "")),
                          tool_calls=list(msg.get("tool_calls", [])))
