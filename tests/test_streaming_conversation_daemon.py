"""Streaming, conversation context, aiad daemon (Dec 15, 2026)."""
import threading
import time

from ai_apply.agent import run_prompt
from ai_apply.config import Config
from ai_apply.daemon.client import DaemonClient
from ai_apply.daemon.server import DaemonServer
from ai_apply.lib.conversation import record_turn, render_context
from ai_apply.lib.streaming import stream_or_generate
from ai_apply.output import Output
from ai_apply.session_store import Session


class ChunkBackend:
    name = "ollama_local"

    def __init__(self):
        self.prompts = []

    def stream(self, prompt, model=None, think=False):
        self.prompts.append(prompt)
        yield "Ansible "
        yield "summary "
        yield "[ansible.md]"

    def generate(self, prompt, model=None, think=False):
        self.prompts.append(prompt)
        return "generated"


def cfg_for(tmp_path):
    cfg = Config()
    cfg.notes_roots = [tmp_path]
    return cfg


def test_stream_or_generate_chunks_and_fallback():
    seen = []
    text = stream_or_generate(ChunkBackend(), "p", model=None,
                              think=False, on_chunk=seen.append)
    assert text == "Ansible summary [ansible.md]"
    assert seen == ["Ansible ", "summary ", "[ansible.md]"]
    seen.clear()
    text = stream_or_generate(ChunkBackend(), "p", model=None,
                              think=False, enabled=False,
                              on_chunk=seen.append)
    assert text == "generated" and seen == ["generated"]


def test_answer_streams_and_records_turn(tmp_path, capsys):
    (tmp_path / "ansible.md").write_text("# Ansible\nplaybooks\n")
    backend = ChunkBackend()
    session = Session(id="t")
    metrics = run_prompt("summarize my notes on ansible", [tmp_path],
                         cfg_for(tmp_path), Output(), session,
                         backend=backend)
    assert metrics.applied == 1 and metrics.failed == 0
    assert "Ansible summary [ansible.md]" in capsys.readouterr().out
    assert session.turns[-1]["reply"] == "Ansible summary [ansible.md]"


def test_conversation_context_reaches_followup(tmp_path):
    (tmp_path / "ansible.md").write_text("# Ansible\nplaybooks\n")
    backend = ChunkBackend()
    session = Session(id="t")
    record_turn(session, "summarize my notes on ansible",
                "Ansible summary [ansible.md]")
    run_prompt("explain that again more simply", [tmp_path],
               cfg_for(tmp_path), Output(), session, backend=backend)
    assert "conversation so far" in backend.prompts[-1]
    assert "Ansible summary" in backend.prompts[-1]
    assert render_context(Session(id="x")) == ""


def _serve(tmp_path, backend=None):
    cfg = cfg_for(tmp_path)
    server = DaemonServer(cfg=cfg, path=tmp_path / "aiad.sock",
                          backend=backend)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = DaemonClient(path=tmp_path / "aiad.sock")
    for _ in range(50):
        try:
            client.ping()
            break
        except Exception:  # noqa: BLE001 -- wait for socket
            time.sleep(0.05)
    return server, client


def test_daemon_ping_status_plugins(tmp_path):
    _server, client = _serve(tmp_path)
    try:
        assert client.ping().text == "pong"
        status = client.status()
        assert "filesystem" in status.fields["plugins"]
        plugins = client.request({"type": "plugins"})
        assert plugins.fields["tools"]
        assert (tmp_path / "aiad.sock").stat().st_mode & 0o777 == 0o600
    finally:
        client.shutdown()


def test_daemon_prompt_streams_and_shares_session(tmp_path, capsys):
    (tmp_path / "ansible.md").write_text("# Ansible\nplaybooks\n")
    server, client = _serve(tmp_path, backend=ChunkBackend())
    try:
        code = client.prompt("summarize my notes on ansible",
                             [tmp_path], session_id="shared1")
        assert code == 0
        assert "Ansible summary" in capsys.readouterr().out
        saved = server.store.load("shared1")
        assert saved.turns[-1]["reply"] == "Ansible summary [ansible.md]"
    finally:
        client.shutdown()


def test_daemon_approval_gate_round_trip(tmp_path):
    target = tmp_path / "old.txt"
    target.write_text("x")
    _server, client = _serve(tmp_path)
    try:
        answers = iter(["n"])
        code = client.prompt(f"delete {target}", [tmp_path],
                             input_fn=lambda q: next(answers))
        assert target.exists()  # declined at the gate, nothing deleted
        assert code in (0, 1)
    finally:
        client.shutdown()


def test_daemon_unknown_request_is_error_not_crash(tmp_path):
    _server, client = _serve(tmp_path)
    try:
        assert client.request({"type": "bogus"}).kind == "error"
        assert client.ping().text == "pong"  # still alive
    finally:
        client.shutdown()
