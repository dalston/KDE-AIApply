"""Production Ollama localhost backend (http://localhost:11434).

Stdlib only (urllib), so no extra dependency. Auto-discovers models via
``/api/tags``. Raises OllamaUnavailable with a plain actionable message
when Ollama is not running; callers must not crash the whole CLI for that.

A missing model is a different failure from a down server: Ollama answers
``/api/generate`` with HTTP 404 for an unpulled model, and urllib raises
that as an HTTPError (a URLError subclass). The old code caught every
URLError as "not reachable", so a missing model was misreported as Ollama
being down. _request now separates the two, and generate/stream/
chat_with_tools pre-check /api/tags so the user gets "model not found,
pull it" before any generation call is made.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterator

from ..config import Config
from .base import (
    LLMBackend,
    LLMMessage,
    ModelInfo,
    ModelNotFoundError,
    OllamaUnavailable,
)


def _unreachable_message(base_url: str) -> str:
    return (
        f"Ollama is not reachable at {base_url}. "
        "Start it (systemctl --user start ollama, or `ollama serve`) "
        "and pull a model, e.g. `ollama pull qwen2.5:7b`. "
        "Non-LLM commands (list/search) still work. "
        "If Ollama is running but localhost fails, it may only listen on "
        "IPv4: set base_url = \"http://127.0.0.1:11434\" in ~/.config/aia/config.toml."
    )


def _request(url: str, payload: dict[str, Any] | None, timeout: int,
             base_url: str = "http://localhost:11434") -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # HTTPError is a URLError subclass: catch it first, or a 404 for a
        # missing model is misreported as the server being down.
        detail = ""
        try:
            detail = str(json.loads(exc.read().decode("utf-8")).get("error", ""))
        except Exception:
            detail = ""
        if exc.code == 404:
            model = (payload or {}).get("model", "")
            raise ModelNotFoundError(
                f"Ollama model not found: {model or detail or 'unknown model'}. "
                f"Ollama answered HTTP 404"
                + (f" ({detail})" if detail and detail != model else "") +
                f". Pull it with `ollama pull {model}`."
                if model else
                f"Ollama answered HTTP 404: {detail or 'model not found'}. "
                "Pull the model with `ollama pull <model>`.") from exc
        raise OllamaUnavailable(
            f"Ollama at {base_url} returned HTTP {exc.code}"
            + (f": {detail}" if detail else ".")
            + " Non-LLM commands (list/search) still work.") from exc
    except urllib.error.URLError as exc:
        raise OllamaUnavailable(_unreachable_message(base_url)) from exc


class OllamaLocalBackend(LLMBackend):
    name = "ollama_local"
    is_local = True

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.base_url = cfg.base_url.rstrip("/")

    def list_models(self) -> list[ModelInfo]:
        data = _request(f"{self.base_url}/api/tags", None,
                        self.cfg.timeout_seconds, self.base_url)
        return [ModelInfo(name=m.get("name", ""), is_local=True)
                for m in data.get("models", [])]

    def model_available(self, model: str) -> bool:
        try:
            return any(self._matches(m.name, model) for m in self.list_models())
        except OllamaUnavailable:
            return False

    @staticmethod
    def _matches(tagged: str, wanted: str) -> bool:
        # Exact match, plus the tag Ollama reports for a bare name
        # ("qwen2.5" -> "qwen2.5:latest").
        return tagged == wanted or tagged == f"{wanted}:latest"

    def _ensure_model(self, model: str) -> None:
        """Raise ModelNotFoundError (not OllamaUnavailable) if unpulled."""
        models = self.list_models()  # OllamaUnavailable propagates: server down
        if any(self._matches(m.name, model) for m in models):
            return
        available = ", ".join(m.name for m in models) or "none"
        raise ModelNotFoundError(
            f"Model '{model}' is not pulled in Ollama "
            f"(available: {available}). "
            f"Pull it with `ollama pull {model}`, "
            "or use a model you have: `aia --model <name> ...`.")

    def _think(self, kwargs: dict[str, Any]) -> bool:
        # Explicit call-site value wins; else config (--think, default false).
        return bool(kwargs.get("think", self.cfg.think))

    def _post(self, path: str, payload: dict[str, Any]) -> Any:
        try:
            return _request(f"{self.base_url}{path}", payload,
                            self.cfg.timeout_seconds, self.base_url)
        except OllamaUnavailable as exc:
            # Some models/harnesses reject "think" outright; retry once
            # without it rather than failing a working setup.
            if "think" not in payload or "think" not in str(exc).lower():
                raise
            retry = {k: v for k, v in payload.items() if k != "think"}
            return _request(f"{self.base_url}{path}", retry,
                            self.cfg.timeout_seconds, self.base_url)

    def generate(self, prompt: str, model: str | None = None, **kwargs: Any) -> str:
        model = model or self.cfg.model
        self._ensure_model(model)
        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": self._think(kwargs),
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_size},
        }
        data = self._post("/api/generate", payload)
        return str(data.get("response", ""))

    def stream(self, prompt: str, model: str | None = None,
               **kwargs: Any) -> Iterator[str]:
        # Pre-check runs at call time (not on first next()), so a missing
        # model fails fast with the right message.
        model = model or self.cfg.model
        self._ensure_model(model)
        return self._stream(prompt, model, self._think(kwargs))

    def _stream(self, prompt: str, model: str, think: bool = False) -> Iterator[str]:
        payload = {
            "model": model,
            "prompt": prompt,
            "stream": True,
            "think": think,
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
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ModelNotFoundError(
                    f"Ollama model not found: {model}. "
                    f"Pull it with `ollama pull {model}`.") from exc
            raise OllamaUnavailable(
                f"Ollama at {self.base_url} returned HTTP {exc.code}.") from exc
        except urllib.error.URLError as exc:
            raise OllamaUnavailable(
                _unreachable_message(self.base_url)) from exc

    def chat_with_tools(self, messages: list[LLMMessage],
                        tools: list[dict[str, Any]],
                        model: str | None = None, **kwargs: Any) -> LLMMessage:
        model = model or self.cfg.model
        self._ensure_model(model)
        payload = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "tools": tools,
            "stream": False,
            "think": self._think(kwargs),
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_size},
        }
        data = self._post("/api/chat", payload)
        msg = data.get("message", {})
        return LLMMessage(role="assistant", content=str(msg.get("content", "")),
                          tool_calls=list(msg.get("tool_calls", [])))
