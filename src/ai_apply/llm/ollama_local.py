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
from ..lib.endpoint import is_loopback_url
from ..lib.endpoints import EndpointConfig
from .base import (
    LLMBackend,
    LLMMessage,
    ModelInfo,
    ModelNotFoundError,
    OllamaUnavailable,
    ToolsUnsupportedError,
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
             base_url: str = "http://localhost:11434",
             headers: dict[str, str] | None = None) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", **(headers or {})})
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
    # The name is historical: base_url may point at a LAN/Tailscale
    # Ollama. Privacy decisions use lib.endpoint.is_loopback_url on
    # the actual URL, never this name or is_local.
    name = "ollama_local"
    is_local = True
    supports_tools = True

    def __init__(self, cfg: Config,
                 endpoint: EndpointConfig | None = None):
        self.cfg = cfg
        self.endpoint = endpoint
        if endpoint is not None:
            self.name = endpoint.name
            self.base_url = endpoint.base_url.rstrip("/")
            self.is_local = is_loopback_url(endpoint.base_url)
        else:
            self.base_url = cfg.base_url.rstrip("/")

    @property
    def _headers(self) -> dict[str, str]:
        # Optional bearer token from the env var the endpoint names;
        # never logged. Z2 needs none (Tailscale is the gate).
        import os
        env = self.endpoint.api_key_env if self.endpoint else ""
        token = os.environ.get(env, "") if env else ""
        return {"Authorization": f"Bearer {token}"} if token else {}

    @property
    def _req_kwargs(self) -> dict[str, Any]:
        headers = self._headers
        return {"headers": headers} if headers else {}

    @property
    def _default_model(self) -> str:
        if self.endpoint is not None and self.endpoint.model:
            return self.endpoint.model
        return self.cfg.model

    def list_models(self) -> list[ModelInfo]:
        # /api/tags is the health/list probe (Z2 blocks /api/version).
        data = _request(f"{self.base_url}/api/tags", None,
                        self.cfg.timeout_seconds, self.base_url,
                        **self._req_kwargs)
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
                            self.cfg.timeout_seconds, self.base_url,
                            **self._req_kwargs)
        except OllamaUnavailable as exc:
            # Some models/harnesses reject "think" outright; retry once
            # without it rather than failing a working setup.
            if "think" not in payload or "think" not in str(exc).lower():
                raise
            retry = {k: v for k, v in payload.items() if k != "think"}
            return _request(f"{self.base_url}{path}", retry,
                            self.cfg.timeout_seconds, self.base_url,
                            **self._req_kwargs)

    def generate(self, prompt: str, model: str | None = None, **kwargs: Any) -> str:
        model = model or self._default_model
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
        model = model or self._default_model
        self._ensure_model(model)
        return self._stream(prompt, model, self._think(kwargs))

    def _stream(self, prompt: str, model: str, think: bool = False) -> Iterator[str]:
        # Same think-retry as _post: a model/harness that rejects
        # "think" gets one retry without it -- but only if nothing
        # has been yielded yet, so tokens never duplicate.
        yielded = False
        for attempt in range(2):
            payload: dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "stream": True,
                "keep_alive": self.cfg.keep_alive,
                "options": {"num_ctx": self.cfg.context_size},
            }
            if attempt == 0:
                payload["think"] = think
            data = json.dumps(payload).encode()
            req = urllib.request.Request(
                f"{self.base_url}/api/generate", data=data,
                headers={"Content-Type": "application/json",
                         **self._headers})
            try:
                with urllib.request.urlopen(
                        req, timeout=self.cfg.timeout_seconds) as resp:
                    for line in resp:
                        if not line.strip():
                            continue
                        chunk = json.loads(line.decode("utf-8"))
                        if text := chunk.get("response"):
                            yielded = True
                            yield text
                return
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = str(json.loads(
                        exc.read().decode("utf-8")).get("error", ""))
                except Exception:  # noqa: BLE001 -- error body is best-effort
                    detail = ""
                if exc.code == 404:
                    raise ModelNotFoundError(
                        f"Ollama model not found: {model}. "
                        f"Pull it with `ollama pull {model}`.") from exc
                if attempt == 0 and not yielded \
                        and "think" in detail.lower():
                    continue
                raise OllamaUnavailable(
                    f"Ollama at {self.base_url} returned HTTP {exc.code}"
                    + (f": {detail}" if detail else ".")) from exc
            except urllib.error.URLError as exc:
                raise OllamaUnavailable(
                    _unreachable_message(self.base_url)) from exc

    def chat_with_tools(self, messages: list[LLMMessage],
                        tools: list[dict[str, Any]],
                        model: str | None = None, **kwargs: Any) -> LLMMessage:
        model = model or self._default_model
        self._ensure_model(model)
        payload = {
            "model": model,
            "messages": [_chat_message(m) for m in messages],
            "tools": tools,
            "stream": False,
            "think": self._think(kwargs),
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_size},
        }
        try:
            data = self._post("/api/chat", payload)
        except OllamaUnavailable as exc:
            # Ollama answers 400 "model does not support tools" for
            # models without a tool template: that is a capability
            # gap, not an outage -- let the loop fall back to plans.
            if "tool" in str(exc).lower():
                raise ToolsUnsupportedError(
                    f"model {model!r} does not support tool calling; "
                    "falling back to JSON plans") from exc
            raise
        msg = data.get("message", {})
        return LLMMessage(role="assistant", content=str(msg.get("content", "")),
                          tool_calls=list(msg.get("tool_calls", [])))


def _chat_message(message: LLMMessage) -> dict[str, Any]:
    """LLMMessage -> Ollama /api/chat message, tool calls included."""
    out: dict[str, Any] = {"role": message.role,
                           "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = message.tool_calls
    if message.role == "tool" and message.tool_name:
        out["tool_name"] = message.tool_name
    return out
