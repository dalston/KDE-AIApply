"""Multi-step agent loop, write-file mode, JSON repair, vi/emacs editor."""
import json

from ai_apply.agent import _parse_llm_json, run_prompt
from ai_apply.config import Config
from ai_apply.output import Output
from ai_apply.session_store import Session, SessionStore
from ai_apply.shell import LineEditor, Shell, readline_settings


def _cfg(tmp_path):
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.vaults, cfg.notes_dirs = [], []
    cfg.auto_approve = True
    cfg.history_file = tmp_path / "history"
    return cfg


class ScriptedBackend:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def generate(self, prompt, model=None, **kwargs):
        self.prompts.append(prompt)
        return self.replies.pop(0)


def test_parse_llm_json_tolerates_small_model_slips():
    assert _parse_llm_json('```json\n{"kind": "done",}\n```')["kind"] == "done"
    assert _parse_llm_json('Here: {"kind": "oneliner", "command": '
                           '"echo a\nb"} ok')["command"] == "echo a\nb"


def test_bad_json_gets_one_repair_retry(tmp_path):
    backend = ScriptedBackend([
        '{"kind": "oneliner", "command": "echo hi" "summary": "x"}',
        json.dumps({"kind": "oneliner", "command": "true",
                    "summary": "ok"})])
    metrics = run_prompt("do the thing", [tmp_path], _cfg(tmp_path),
                         Output(), Session(id="t"), backend=backend)
    assert metrics.failed == 0 and len(backend.prompts) == 2
    assert "not valid JSON" in backend.prompts[1]


def test_write_hledger_rules_from_csv(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    csv_file = tmp_path / "100.csv"
    csv_file.write_text("Date,Description,Amount\n2026-12-01,COFFEE,-4.50\n")
    backend = ScriptedBackend([
        ("skip 1\nfields date, description, amount\n"
         "account1 assets:bank:checking\namount %amount\n")])
    metrics = run_prompt(
        "write an hledger plaintext accounting .rules file for "
        "importing the @100.csv bank export",
        [csv_file], _cfg(tmp_path), Output(), Session(id="t"),
        backend=backend)
    rules = tmp_path / "100.rules"
    assert metrics.failed == 0 and rules.is_file()
    assert "fields date" in rules.read_text()
    assert "COFFEE" in backend.prompts[0]  # csv sample reached model
    assert "wrote" in capsys.readouterr().out


def test_multistep_loop_observes_and_continues(tmp_path, capsys):
    marker = tmp_path / "step2"
    backend = ScriptedBackend([
        json.dumps({"kind": "oneliner", "command": "echo first-output",
                    "summary": "step one", "more_steps": True}),
        json.dumps({"kind": "oneliner",
                    "command": f"touch '{marker}'",
                    "summary": "step two", "more_steps": True}),
        json.dumps({"kind": "done", "summary": "all done"})])
    metrics = run_prompt("do a two step thing", [tmp_path], _cfg(tmp_path),
                         Output(), Session(id="t"), backend=backend)
    assert metrics.failed == 0 and metrics.applied == 2
    assert marker.exists()
    assert "first-output" in backend.prompts[1]  # observation fed back
    assert "all done" in capsys.readouterr().out


def test_failed_step_gets_repair_attempt(tmp_path):
    backend = ScriptedBackend([
        json.dumps({"kind": "oneliner", "command": "false",
                    "summary": "broken"}),
        json.dumps({"kind": "oneliner", "command": "true",
                    "summary": "fixed"})])
    metrics = run_prompt("do the thing", [tmp_path], _cfg(tmp_path),
                         Output(), Session(id="t"), backend=backend)
    assert metrics.failed == 0 and metrics.applied == 1
    assert "Exit code: 1" in backend.prompts[1]


def test_tab_accepts_and_ctrl_n_p_navigate(tmp_path):
    (tmp_path / "alpha.md").write_text("x")
    (tmp_path / "alpine.md").write_text("x")
    editor = LineEditor(cwd=tmp_path)
    for char in "read @alp":
        editor.feed(char)
    assert editor.menu == ["alpha.md", "alpine.md"]
    editor.feed("CTRL_N")
    editor.feed("TAB")
    assert editor.buffer == "read @alpine.md "
    editor.feed("CTRL_U")
    editor.history = ["first", "second"]
    editor.feed("CTRL_P")
    assert editor.buffer == "second"
    editor.feed("CTRL_P")
    assert editor.buffer == "first"
    editor.feed("CTRL_N")
    assert editor.buffer == "second"


def test_vi_mode_motions_and_operators(tmp_path):
    editor = LineEditor(cwd=tmp_path)  # vi is the default
    for char in "hello world":
        editor.feed(char)
    editor.feed("ESC")
    assert editor.mode == "normal" and editor.cursor == 10
    editor.feed("b")
    assert editor.cursor == 6
    editor.feed("x")  # delete 'w'
    assert editor.buffer == "hello orld"
    editor.feed("u")
    assert editor.buffer == "hello world"
    editor.feed("A")
    assert editor.mode == "insert" and editor.cursor == 11
    editor.feed("ESC")
    editor.feed("d")
    editor.feed("d")
    assert editor.buffer == ""


def test_emacs_mode_and_inputrc(tmp_path, monkeypatch):
    editor = LineEditor(cwd=tmp_path, editing_mode="emacs")
    for char in "hello world":
        editor.feed(char)
    editor.feed("ESC")  # no normal mode in emacs
    assert editor.mode == "insert"
    editor.feed("ALT_B")
    assert editor.cursor == 6
    editor.feed("CTRL_A")
    assert editor.cursor == 0
    inputrc = tmp_path / "inputrc"
    inputrc.write_text("set editing-mode emacs\nset history-size 42\n")
    monkeypatch.setenv("INPUTRC", str(inputrc))
    mode, _history, size = readline_settings(_cfg(tmp_path))
    assert mode == "emacs" and size == 42


def test_shell_history_appended_bash_like(tmp_path):
    cfg = _cfg(tmp_path)
    shell = Shell(cfg, Output(), Session(id="s"), SessionStore(tmp_path),
                  cwd=tmp_path)
    shell.handle_line("/status")
    shell.handle_line("/mode emacs")
    assert cfg.editing_mode == "emacs"
    shell.handle_line("/steps 3")
    assert cfg.max_steps == 3
    lines = (tmp_path / "history").read_text().splitlines()
    assert lines[-3:] == ["/status", "/mode emacs", "/steps 3"]
    shell2 = Shell(cfg, Output(), Session(id="s"), SessionStore(tmp_path),
                   cwd=tmp_path)
    assert "/steps 3" in shell2.editor.history
