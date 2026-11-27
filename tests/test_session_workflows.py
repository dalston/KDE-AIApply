"""Session store, working sets, approval gate, planner, Ollama mock."""
from pathlib import Path

import pytest

from ai_apply.config import Config
from ai_apply.executor import approval_gate, run_plan
from ai_apply.llm.base import OllamaUnavailable
from ai_apply.llm.ollama_local import OllamaLocalBackend
from ai_apply.output import Output
from ai_apply.planner import plan
from ai_apply.session_store import SessionStore


def test_session_working_sets_roundtrip(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()
    session.set_working_set("set1", ["/tmp/b.md", "/tmp/a.md", "/tmp/a.md"])
    assert session.get_working_set("set1") == ["/tmp/a.md", "/tmp/b.md"]
    assert session.get_working_set("last") == ["/tmp/a.md", "/tmp/b.md"]
    assert session.get_working_set("@set1") == ["/tmp/a.md", "/tmp/b.md"]
    store.save(session)
    loaded = store.load(session.id)
    assert loaded.get_working_set("set1") == ["/tmp/a.md", "/tmp/b.md"]
    assert session.id in store.list_sessions()


def test_session_resume_missing_raises(tmp_path):
    store = SessionStore(tmp_path)
    with pytest.raises(FileNotFoundError):
        store.load("nope123")


def test_planner_list_is_readonly_no_approval(tmp_path):
    cfg = Config()
    p = plan("list files", [tmp_path], cfg)
    assert p.kind == "oneliner"
    assert not p.requires_approval


def test_planner_search_is_tool(tmp_path):
    cfg = Config()
    p = plan("search TODO", [tmp_path], cfg)
    assert p.kind == "tool"


def test_approval_gate_yes_no_skip():
    cfg = Config()
    out = Output()
    p = plan("delete things", [Path("/tmp/x")], cfg)
    assert approval_gate(p, cfg, out, input_fn=lambda _: "y") == "y"
    assert approval_gate(p, cfg, out, input_fn=lambda _: "n") == "n"
    assert approval_gate(p, cfg, out, input_fn=lambda _: "s") == "s"


def test_run_plan_dry_run_executes_nothing(tmp_path):
    cfg = Config()
    out = Output()
    target = tmp_path / "out.txt"
    p = plan("list files", [tmp_path], cfg)
    assert run_plan(p, cfg, out, dry_run=True) == 0
    assert not target.exists()


def test_ollama_unavailable_is_graceful(monkeypatch):
    cfg = Config()
    cfg.base_url = "http://localhost:1"
    cfg.timeout_seconds = 2
    backend = OllamaLocalBackend(cfg)
    with pytest.raises(OllamaUnavailable):
        backend.list_models()
