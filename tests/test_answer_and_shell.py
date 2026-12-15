"""Answer mode (summarize never executes), intent guard, aia shell."""

import pytest

from ai_apply.agent import run_prompt
from ai_apply.config import Config
from ai_apply.output import Output
from ai_apply.planner import plan_from_llm, validate_intent
from ai_apply.session_store import Session, SessionStore
from ai_apply.shell import LineEditor, Shell, complete_path, expand_at_refs


def _cfg(tmp_path):
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.vaults, cfg.notes_dirs = [tmp_path], []
    return cfg


class AnswerBackend:
    def __init__(self, reply="Ansible summary [ansible.md]"):
        self.reply, self.prompt = reply, ""

    def generate(self, prompt, model=None, **kwargs):
        self.prompt = prompt
        return self.reply


def test_summarize_answers_from_notes_and_executes_nothing(tmp_path, capsys):
    note = tmp_path / "ansible.md"
    note.write_text("# Ansible\nPlaybooks are YAML. Roles group tasks.")
    cfg = _cfg(tmp_path)
    cfg.auto_approve = True  # the Dec 14 failure mode
    backend = AnswerBackend()
    metrics = run_prompt("summarize my notes on ansible", [tmp_path], cfg,
                         Output(), Session(id="t"), backend=backend)
    assert metrics.failed == 0 and metrics.applied == 1
    assert note.exists()  # not trashed
    assert "Playbooks are YAML" in backend.prompt
    assert "Ansible summary" in capsys.readouterr().out


def test_summarize_no_matching_notes_fails_plainly(tmp_path, capsys):
    cfg = _cfg(tmp_path)
    backend = AnswerBackend()
    metrics = run_prompt("summarize my notes on ansible", [tmp_path], cfg,
                         Output(), Session(id="t"), backend=backend)
    assert metrics.failed == 1 and backend.prompt == ""
    assert "no matching notes" in capsys.readouterr().err


def test_intent_guard_refuses_unasked_destruction(tmp_path):
    plan = plan_from_llm(
        {"kind": "oneliner", "command": "gio trash /tmp/x.txt*",
         "summary": "Scheduled notes for deletion"}, [tmp_path])
    assert plan.destructive
    with pytest.raises(ValueError, match="never asked"):
        validate_intent("tidy my notes folder", plan)
    with pytest.raises(ValueError, match="read-only"):
        validate_intent("summarize my notes", plan)
    assert validate_intent("delete the old notes", plan) is plan


def test_editor_slash_and_at_menus(tmp_path):
    (tmp_path / "ansible.md").write_text("x")
    (tmp_path / "notes").mkdir()
    editor = LineEditor(cwd=tmp_path)
    for char in "/th":
        editor.feed(char)
    assert editor.menu == ["/think"]
    assert editor.feed("ENTER") is None  # accepts completion
    assert editor.buffer == "/think "
    editor.feed("CTRL_U")
    for char in "summarize @ans":
        editor.feed(char)
    assert editor.menu == ["ansible.md"]
    editor.feed("ENTER")
    assert editor.buffer == "summarize @ansible.md "
    assert editor.feed("ENTER") == "submit"
    assert editor.result == "summarize @ansible.md "
    assert complete_path("", tmp_path)[0] == "notes/"  # dirs first


def test_editor_menu_navigation_and_history(tmp_path):
    editor = LineEditor(cwd=tmp_path)
    editor.feed("/")
    assert len(editor.menu) > 3
    editor.feed("CTRL_N")
    assert editor.menu_idx == 1
    editor.feed("CTRL_P")
    assert editor.menu_idx == 0
    editor.feed("TAB")  # Tab accepts the selected item
    assert editor.buffer == "/help "
    editor.feed("CTRL_U")
    for char in "hello":
        editor.feed(char)
    editor.feed("ENTER")
    editor.feed("UP")
    assert editor.buffer == "hello"


def test_expand_at_refs_attaches_content_and_reports_missing(tmp_path):
    note = tmp_path / "a b.md"
    note.write_text("attached body")
    cfg = _cfg(tmp_path)
    prompt, targets, errors = expand_at_refs(
        "summarize @{a b.md} and @missing.md", cfg, cwd=tmp_path)
    assert targets == [note.resolve()] or targets == [note]
    assert "attached body" in prompt
    assert errors == ["@missing.md: not found"]


def test_shell_slash_commands_configure_session(tmp_path, capsys):
    cfg = _cfg(tmp_path)
    out = Output()
    shell = Shell(cfg, out, Session(id="s1"), SessionStore(tmp_path))
    assert shell.handle_line("/think true")
    assert cfg.think is True
    shell.handle_line("/think")  # toggle
    assert cfg.think is False
    shell.handle_line("/model qwen3:8b")
    shell.handle_line("/auto-approve true")
    shell.handle_line("/dry-run true")
    assert cfg.model == "qwen3:8b" and cfg.auto_approve and shell.dry_run
    shell.handle_line("/status")
    shown = capsys.readouterr().out
    assert "model: qwen3:8b" in shown and "dry-run: true" in shown
    shell.handle_line("/bogus")
    assert "unknown command" in capsys.readouterr().err
    assert shell.handle_line("/exit") is False


def test_shell_prompt_with_at_ref_answers(tmp_path, capsys):
    note = tmp_path / "ansible.md"
    note.write_text("Playbooks are YAML.")
    cfg = _cfg(tmp_path)
    backend = AnswerBackend()
    shell = Shell(cfg, Output(), Session(id="s1"), SessionStore(tmp_path),
                  backend=backend, cwd=tmp_path)
    assert shell.handle_line("summarize @ansible.md")
    assert "Playbooks are YAML" in backend.prompt
    assert "Ansible summary" in capsys.readouterr().out
