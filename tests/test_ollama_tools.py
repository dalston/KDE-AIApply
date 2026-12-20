"""Ollama /api/chat tool calling + streaming think-retry (mock HTTP).

No live Ollama: urlopen is faked. Real-model tool calling is a
workstation check (ROADMAP.md).
"""
import io
import json
import urllib.error

import pytest

from ai_apply.config import Config
from ai_apply.llm.base import LLMMessage, ToolsUnsupportedError
from ai_apply.llm.ollama_local import OllamaLocalBackend


class _Response:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, bytes) \
            else json.dumps(payload).encode()

    def read(self):
        return self._body

    def __iter__(self):
        return iter(self._body.splitlines(keepends=True))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _backend(monkeypatch, handler):
    backend = OllamaLocalBackend(Config())
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req)
        if req.full_url.endswith("/api/tags"):
            return _Response({"models": [{"name": "qwen2.5:7b"}]})
        return handler(req)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    return backend, calls


def test_chat_with_tools_sends_tools_and_parses_calls(monkeypatch):
    def handler(req):
        payload = json.loads(req.data)
        assert payload["tools"][0]["function"]["name"] == "filesystem__search"
        # Tool result message round-trips with its tool_name.
        assert payload["messages"][-1]["tool_name"] == "filesystem__search"
        return _Response({"message": {
            "role": "assistant", "content": "",
            "tool_calls": [{"function": {
                "name": "filesystem__search",
                "arguments": {"pattern": "x"}}}]}})

    backend, _ = _backend(monkeypatch, handler)
    reply = backend.chat_with_tools(
        [LLMMessage(role="user", content="find x"),
         LLMMessage(role="tool", content="hits",
                    tool_name="filesystem__search")],
        [{"type": "function", "function": {"name": "filesystem__search"}}])
    assert reply.tool_calls[0]["function"]["name"] == "filesystem__search"
    assert reply.tool_calls[0]["function"]["arguments"] == {"pattern": "x"}


def test_model_without_tools_raises_unsupported(monkeypatch):
    def handler(req):
        raise urllib.error.HTTPError(
            req.full_url, 400, "Bad Request", {},
            io.BytesIO(json.dumps(
                {"error": "model does not support tools"}).encode()))

    backend, _ = _backend(monkeypatch, handler)
    with pytest.raises(ToolsUnsupportedError):
        backend.chat_with_tools(
            [LLMMessage(role="user", content="hi")], [])


def test_stream_think_rejection_retries_without_think(monkeypatch):
    attempts = []

    def handler(req):
        payload = json.loads(req.data)
        attempts.append("think" in payload)
        if "think" in payload:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {},
                io.BytesIO(json.dumps(
                    {"error": "think is not supported"}).encode()))
        return _Response(b'{"response":"hel"}\n{"response":"lo"}\n')

    backend, _ = _backend(monkeypatch, handler)
    assert "".join(backend.stream("hi", think=True)) == "hello"
    assert attempts == [True, False]
