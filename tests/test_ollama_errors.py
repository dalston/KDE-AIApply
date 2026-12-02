"""Missing-model vs server-down errors must not be confused.

Regression test for the Dec 2, 2026 Tumbleweed report: `aia` said
"Ollama is not reachable on localhost:11434" when Ollama was up and only
the model was missing. Ollama answers /api/generate with HTTP 404 for an
unpulled model, and urllib raises that as an HTTPError, a URLError
subclass, so the old catch-all turned it into "not reachable".
"""
import io
import json
import urllib.error

import pytest

from ai_apply.config import Config
from ai_apply.llm.base import ModelNotFoundError, OllamaUnavailable
from ai_apply.llm.ollama_local import OllamaLocalBackend


class _FakeResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _tags(models):
    return _FakeResponse({"models": [{"name": m} for m in models]})


def test_generate_404_is_model_not_found_not_unreachable(monkeypatch):
    """A 404 from /api/generate names the missing model."""
    cfg = Config()
    backend = OllamaLocalBackend(cfg)

    def fake_urlopen(req, timeout=None):
        # list_models (pre-flight) says the model is not there; generate
        # is never reached, so any call after tags is a test failure.
        if req.full_url.endswith("/api/tags"):
            return _tags(["llama3:8b"])
        raise AssertionError(f"unexpected call to {req.full_url}")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ModelNotFoundError) as excinfo:
        backend.generate("hello")
    assert "qwen2.5:7b" in str(excinfo.value)
    assert "ollama pull qwen2.5:7b" in str(excinfo.value)
    assert "not reachable" not in str(excinfo.value)


def test_request_404_without_preflight_still_says_model_not_found(monkeypatch):
    """If a 404 does reach _request, it must not become 'not reachable'."""
    from ai_apply.llm.ollama_local import _request

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url, 404, "Not Found", {},
            io.BytesIO(b'{"error": "model \'qwen2.5:7b\' not found"}'))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ModelNotFoundError) as excinfo:
        _request("http://localhost:11434/api/generate",
                 {"model": "qwen2.5:7b", "prompt": "hi"}, 5)
    assert "qwen2.5:7b" in str(excinfo.value)
    assert "not reachable" not in str(excinfo.value)


def test_connection_refused_is_still_unreachable(monkeypatch):
    cfg = Config()
    cfg.base_url = "http://localhost:1"
    cfg.timeout_seconds = 2
    backend = OllamaLocalBackend(cfg)

    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(OllamaUnavailable) as excinfo:
        backend.list_models()
    assert "not reachable" in str(excinfo.value)


def test_generate_succeeds_when_model_is_pulled(monkeypatch):
    cfg = Config()
    backend = OllamaLocalBackend(cfg)
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if req.full_url.endswith("/api/tags"):
            return _tags(["qwen2.5:7b"])
        return _FakeResponse({"response": "hi there"})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert backend.generate("hello") == "hi there"
    assert any(u.endswith("/api/generate") for u in calls)


def test_stream_fails_fast_on_missing_model(monkeypatch):
    cfg = Config()
    backend = OllamaLocalBackend(cfg)

    def fake_urlopen(req, timeout=None):
        return _tags([])

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    # stream() pre-checks, so this raises at call time, not on first next().
    with pytest.raises(ModelNotFoundError):
        backend.stream("hello")
