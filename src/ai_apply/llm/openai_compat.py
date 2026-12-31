"""OpenAI-API-compatible backend: any /chat/completions server.

Works with OpenAI itself and custom endpoints (llama.cpp, vLLM,
LM Studio, Ollama's /v1, gateways...). Stdlib urllib only. The API
key comes from the env var named by the endpoint's ``api_key_env``
(default OPENAI_API_KEY) and is sent as a Bearer header; it is never
logged, printed, or put in an error message.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

from ..config import Config
from ..lib.endpoint import is_loopback_url
from ..lib.endpoints import EndpointConfig
from .base import (
    BackendNotConfigured,
    LLMBackend,
    LLMMessage,
    ModelInfo,
    ModelNotFoundError,
    OllamaUnavailable,
    ToolsUnsupportedError,
)


def _api_root(base_url: str) -> str:
    """Accept https://host, https://host/v1, or a deeper prefix."""
    url = base_url.rstrip("/")
    return url if url.endswith("/v1") else f"{url}/v1"


class OpenAICompatBackend(LLMBackend):
    supports_tools = True

    def __init__(self, cfg: Config, endpoint: EndpointConfig):
        self.cfg = cfg
        self.endpoint = endpoint
        self.name = endpoint.name
        self.base_url = _api_root(endpoint.base_url)
        self.is_local = is_loopback_url(endpoint.base_url)
        self._key_env = endpoint.api_key_env or "OPENAI_API_KEY"

    # -- plumbing ------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if key := os.environ.get(self._key_env, ""):
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _model(self, model: str | None) -> str:
        chosen = model or self.endpoint.model or self.cfg.model
        if not chosen:
            raise BackendNotConfigured(
                f"endpoint {self.name!r} has no model; set model in "
                f"[llm.endpoints.{self.name}] or pass --model")
        return chosen

    def _fail(self, exc: urllib.error.HTTPError, model: str) -> Exception:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            err = body.get("error", {})
            detail = str(err.get("message", "") if isinstance(err, dict)
                         else err)
        except Exception:  # noqa: BLE001 -- error body is best-effort
            detail = ""
        if exc.code == 404:
            return ModelNotFoundError(
                f"Model '{model}' not found at endpoint {self.name!r} "
                f"({self.base_url}, HTTP 404"
                + (f": {detail}" if detail else "") + "). "
                "Check the model name: `aia endpoints` lists endpoints.")
        if exc.code in (401, 403):
            return BackendNotConfigured(
                f"endpoint {self.name!r} rejected the request "
                f"(HTTP {exc.code}); check env {self._key_env} is set "
                "to a valid API key for this endpoint.")
        if exc.code == 400 and "tool" in detail.lower():
            return ToolsUnsupportedError(
                f"model {model!r} at {self.name!r} does not support "
                "tool calling; falling back to JSON plans")
        return OllamaUnavailable(
            f"endpoint {self.name!r} at {self.base_url} returned "
            f"HTTP {exc.code}" + (f": {detail}" if detail else "."))

    def _post(self, path: str, payload: dict[str, Any]) -> Any:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode(), headers=self._headers())
        try:
            with urllib.request.urlopen(
                    req, timeout=self.cfg.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise self._fail(exc, str(payload.get("model", ""))) from exc
        except urllib.error.URLError as exc:
            raise OllamaUnavailable(
                f"endpoint {self.name!r} is not reachable at "
                f"{self.base_url}. Check the server is running and "
                "base_url in config.toml is right (`aia endpoints`). "
                "Non-LLM commands (list/search) still work.") from exc

    # -- LLMBackend surface --------------------------------------------
    def list_models(self) -> list[ModelInfo]:
        req = urllib.request.Request(f"{self.base_url}/models",
                                     headers=self._headers())
        try:
            with urllib.request.urlopen(
                    req, timeout=self.cfg.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise self._fail(exc, "") from exc
        except urllib.error.URLError as exc:
            raise OllamaUnavailable(
                f"endpoint {self.name!r} is not reachable at "
                f"{self.base_url}.") from exc
        return [ModelInfo(name=str(m.get("id", "")),
                          is_local=self.is_local, cost_tier="remote")
                for m in data.get("data", [])]

    def generate(self, prompt: str, model: str | None = None,
                 **kwargs: Any) -> str:
        data = self._post("/chat/completions", {
            "model": self._model(model),
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        })
        return _content(data)

    def stream(self, prompt: str, model: str | None = None,
               **kwargs: Any) -> Iterator[str]:
        chosen = self._model(model)
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps({
                "model": chosen,
                "messages": [{"role": "user", "content": prompt}],
                "stream": True}).encode(),
            headers=self._headers())
        try:
            resp = urllib.request.urlopen(
                req, timeout=self.cfg.timeout_seconds)
        except urllib.error.HTTPError as exc:
            raise self._fail(exc, chosen) from exc
        except urllib.error.URLError as exc:
            raise OllamaUnavailable(
                f"endpoint {self.name!r} is not reachable at "
                f"{self.base_url}.") from exc
        return _sse_tokens(resp)

    def chat_with_tools(self, messages: list[LLMMessage],
                        tools: list[dict[str, Any]],
                        model: str | None = None,
                        **kwargs: Any) -> LLMMessage:
        data = self._post("/chat/completions", {
            "model": self._model(model),
            "messages": [_chat_message(m) for m in messages],
            "tools": tools,
            "stream": False,
        })
        choices = data.get("choices") or [{}]
        msg = choices[0].get("message", {})
        return LLMMessage(role="assistant",
                          content=str(msg.get("content") or ""),
                          tool_calls=list(msg.get("tool_calls") or []))


def _content(data: dict[str, Any]) -> str:
    choices = data.get("choices") or [{}]
    return str(choices[0].get("message", {}).get("content") or "")


def _sse_tokens(resp: Any) -> Iterator[str]:
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                return
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or [{}]
            text = choices[0].get("delta", {}).get("content")
            if text:
                yield str(text)


def _chat_message(message: LLMMessage) -> dict[str, Any]:
    """LLMMessage -> OpenAI chat message. Tool results need a
    tool_call_id; ids from the server round-trip in tool_calls, and
    a stable synthetic id covers the rest."""
    if message.role == "tool":
        return {"role": "tool",
                "tool_call_id": f"call_{message.tool_name or 'tool'}",
                "content": message.content}
    out: dict[str, Any] = {"role": message.role,
                           "content": message.content}
    if message.tool_calls:
        calls = []
        for call in message.tool_calls:
            fn = call.get("function") or {}
            args = fn.get("arguments", {})
            calls.append({
                "id": call.get("id") or f"call_{fn.get('name', 'tool')}",
                "type": "function",
                "function": {
                    "name": fn.get("name", ""),
                    "arguments": args if isinstance(args, str)
                    else json.dumps(args),
                }})
        out["tool_calls"] = calls
    return out
