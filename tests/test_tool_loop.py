"""Tool-calling loop: model proposes, aia gates + executes locally.

Fake backend scripts tool_calls; no Ollama involved. Covers gating
(read auto, mutating gated, destructive intent guard), unknown tools,
provider errors fed back, dry-run, and fallback when unsupported.
"""
import json

from ai_apply.agent import run_prompt
from ai_apply.config import Config
from ai_apply.lib.tool_loop import run_tool_loop
from ai_apply.llm.base import LLMMessage, ToolsUnsupportedError
from ai_apply.output import Output
from ai_apply.session_store import Session
from ai_apply.tools import build_registry


def _cfg(tmp_path, **overrides):
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.vaults, cfg.notes_dirs = [], []
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def _call(name, args):
    return {"function": {"name": name, "arguments": args}}


class ScriptedBackend:
    supports_tools = True

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen_tools = []
        self.seen_messages = []

    def chat_with_tools(self, messages, tools, model=None, **kwargs):
        self.seen_tools.append(tools)
        self.seen_messages.append(list(messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_read_tool_runs_without_gate_then_summary(tmp_path):
    (tmp_path / "a.txt").write_text("hello needle\n")
    backend = ScriptedBackend([
        LLMMessage(role="assistant", content="", tool_calls=[
            _call("filesystem__search",
                  {"pattern": "needle", "targets": [str(tmp_path)]})]),
        LLMMessage(role="assistant", content="Found needle in a.txt."),
    ])
    cfg = _cfg(tmp_path)
    registry = build_registry(cfg)
    try:
        result = run_tool_loop("find needle", [tmp_path], cfg, Output(),
                               backend, "m", registry,
                               input_fn=lambda _: "n")  # gate would refuse
    finally:
        registry.close()
    assert result is not None
    assert (result.applied, result.failed) == (1, 0)
    assert result.summary == "Found needle in a.txt."
    tool_msg = backend.seen_messages[1][-1]
    assert tool_msg.role == "tool" and "needle" in tool_msg.content
    offered = {t["function"]["name"] for t in backend.seen_tools[0]}
    assert "filesystem__search" in offered
    assert "shell__run_oneliner" in offered


def test_mutating_tool_gated_refusal_stops(tmp_path):
    target = tmp_path / "keep.txt"
    target.write_text("x")
    backend = ScriptedBackend([
        LLMMessage(role="assistant", content="", tool_calls=[
            _call("filesystem__patch",
                  {"path": str(target), "old": "x", "new": "y"})]),
    ])
    cfg = _cfg(tmp_path)
    registry = build_registry(cfg)
    try:
        result = run_tool_loop("patch keep.txt", [tmp_path], cfg, Output(),
                               backend, "m", registry,
                               input_fn=lambda _: "n")
    finally:
        registry.close()
    assert result.skipped == 1 and result.applied == 0
    assert target.read_text() == "x"


def test_mutating_tool_approved_executes(tmp_path):
    target = tmp_path / "keep.txt"
    target.write_text("x")
    backend = ScriptedBackend([
        LLMMessage(role="assistant", content="", tool_calls=[
            _call("filesystem__patch",
                  {"path": str(target), "old": "x", "new": "y"})]),
        LLMMessage(role="assistant", content="Patched."),
    ])
    cfg = _cfg(tmp_path)
    registry = build_registry(cfg)
    try:
        result = run_tool_loop("patch keep.txt", [tmp_path], cfg, Output(),
                               backend, "m", registry,
                               input_fn=lambda _: "y")
    finally:
        registry.close()
    assert result.applied == 1 and target.read_text() == "y"


def test_destructive_shell_needs_destructive_verb(tmp_path):
    backend = ScriptedBackend([
        LLMMessage(role="assistant", content="", tool_calls=[
            _call("shell__run_oneliner", {"command": "rm -rf /tmp/x"})]),
        LLMMessage(role="assistant", content="Refused, understood."),
    ])
    cfg = _cfg(tmp_path, auto_approve=True)
    registry = build_registry(cfg)
    try:
        result = run_tool_loop("tidy up please", [tmp_path], cfg, Output(),
                               backend, "m", registry,
                               input_fn=lambda _: "y")
    finally:
        registry.close()
    assert result.applied == 0 and result.failed == 1
    assert "destructive" in backend.seen_messages[1][-1].content


def test_unknown_tool_reported_not_run(tmp_path):
    backend = ScriptedBackend([
        LLMMessage(role="assistant", content="", tool_calls=[
            _call("nope__missing", {})]),
        LLMMessage(role="assistant", content="OK, no such tool."),
    ])
    cfg = _cfg(tmp_path)
    registry = build_registry(cfg)
    try:
        result = run_tool_loop("do a thing", [tmp_path], cfg, Output(),
                               backend, "m", registry,
                               input_fn=lambda _: "y")
    finally:
        registry.close()
    assert result.failed == 1 and result.applied == 0
    assert "unknown tool" in backend.seen_messages[1][-1].content


def test_dry_run_executes_nothing(tmp_path):
    marker = tmp_path / "marker"
    backend = ScriptedBackend([
        LLMMessage(role="assistant", content="", tool_calls=[
            _call("shell__run_oneliner",
                  {"command": f"touch {marker}"})]),
        LLMMessage(role="assistant", content="Would touch marker."),
    ])
    cfg = _cfg(tmp_path)
    registry = build_registry(cfg)
    try:
        result = run_tool_loop("touch marker", [tmp_path], cfg, Output(),
                               backend, "m", registry, dry_run=True,
                               input_fn=lambda _: "y")
    finally:
        registry.close()
    assert not marker.exists() and result.skipped == 1


def test_unsupported_model_falls_back_to_json_plan(tmp_path):
    class Unsupported(ScriptedBackend):
        def chat_with_tools(self, *a, **k):
            raise ToolsUnsupportedError("no tools")

        def generate(self, prompt, model=None, **kwargs):
            return json.dumps({"kind": "oneliner", "command": "true",
                               "summary": "noop"})

    metrics = run_prompt("do a thing", [tmp_path], _cfg(tmp_path),
                         Output(), Session(id="t"),
                         input_fn=lambda _: "y", backend=Unsupported([]))
    assert metrics.failed == 0 and metrics.applied == 1


def test_private_tools_hidden_from_remote_endpoint(tmp_path):
    cfg = _cfg(tmp_path, base_url="http://z2.tailnet.ts.net:11435")
    registry = build_registry(cfg)
    try:
        names = {s.name for s in registry.specs(cfg, allow_private=False)}
    finally:
        registry.close()
    assert not any(n.startswith("knowledge_notes__") for n in names)
    assert "plasma_clipboard__get" not in names
    assert "filesystem__search" in names  # non-private tools remain


def test_approval_modes(tmp_path):
    from ai_apply.plugins.base import RiskLevel
    from ai_apply.tools.provider import ToolSpec
    read = ToolSpec("p", "read", "", risk=RiskLevel.READ)
    write = ToolSpec("p", "write", "", risk=RiskLevel.MODIFY)
    cfg = _cfg(tmp_path)
    assert read.needs_approval(cfg) is False
    assert write.needs_approval(cfg) is True
    cfg.tools_approval = "always"
    assert read.needs_approval(cfg) is True
    cfg.tools_approval = "never"
    assert write.needs_approval(cfg) is False
    # Per-tool config beats the mode.
    write.always_approve = True
    assert write.needs_approval(cfg) is True
