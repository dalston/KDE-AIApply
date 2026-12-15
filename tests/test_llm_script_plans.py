"""LLM script plans: validation, approval gate, permissions, dry-run."""
import json
import os
import stat

import pytest

from ai_apply.agent import run_prompt
from ai_apply.config import Config
from ai_apply.executor import run_plan
from ai_apply.output import Output
from ai_apply.planner import plan, plan_from_llm
from ai_apply.session_store import Session


class FakeBackend:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def generate(self, prompt, model=None, **kwargs):
        self.prompts.append(prompt)
        return self.reply


def _cfg(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    cfg.vaults, cfg.notes_dirs = [], []
    return cfg


def test_script_plan_normalised_and_destructive_scanned(tmp_path):
    p = plan_from_llm(
        {"kind": "script", "script_kind": "bash",
         "source": "```bash\nrm -rf \"$1\"\n```", "summary": "clean"},
        [tmp_path])
    source = p.script_path.read_text()
    assert source.startswith("#!/usr/bin/env bash\nset -euo pipefail\n")
    assert "```" not in source and p.destructive is True
    assert stat.S_IMODE(os.stat(p.script_path).st_mode) == 0o700


def test_python_script_and_oneliner_plans(tmp_path):
    p = plan_from_llm({"kind": "script", "script_kind": "python",
                       "command": "print('hi')"}, [tmp_path])
    assert p.script_path.suffix == ".py"
    assert p.script_path.read_text().startswith("#!/usr/bin/env python3")
    p = plan_from_llm({"kind": "oneliner", "command": "ls -la"}, [tmp_path])
    assert (p.kind, p.requires_approval) == ("oneliner", True)


@pytest.mark.parametrize("data", [
    {"kind": "tool", "command": "filesystem.search x"},
    {"kind": "script", "source": "   "},
    {"kind": "script", "script_kind": "ruby", "source": "puts 1"},
    {"kind": "oneliner", "command": "ls\nrm x"},
    {"kind": "oneliner"},
    "not a dict",
])
def test_invalid_llm_plans_refused(data, tmp_path):
    with pytest.raises(ValueError):
        plan_from_llm(data, [tmp_path])


def test_multi_step_prompt_goes_to_llm_not_empty_script(tmp_path):
    p = plan("rename all .txt files to .md", [tmp_path], _cfg(tmp_path))
    assert p.kind == "tool" and p.script_path is None


def test_agent_runs_approved_script_end_to_end(tmp_path, capsys):
    target = tmp_path / "a.txt"
    target.write_text("x")
    reply = json.dumps({
        "kind": "script", "script_kind": "bash",
        "source": f"mv '{target}' '{tmp_path}/a.md'\necho renamed",
        "summary": "rename a.txt to a.md"})
    metrics = run_prompt("rename all txt files", [tmp_path], _cfg(tmp_path),
                         Output(), Session(id="t"), input_fn=lambda _: "y",
                         backend=FakeBackend(reply))
    assert metrics.failed == 0 and (tmp_path / "a.md").is_file()
    assert "renamed" in capsys.readouterr().out


def test_agent_rejects_malformed_reply_and_executes_nothing(tmp_path):
    metrics = run_prompt("do a thing", [tmp_path], _cfg(tmp_path), Output(),
                         Session(id="t"), input_fn=lambda _: "y",
                         backend=FakeBackend("sure! rm -rf /"))
    assert metrics.failed == 1


def test_dry_run_shows_script_and_executes_nothing(tmp_path, capsys):
    marker = tmp_path / "marker"
    p = plan_from_llm({"kind": "script", "source": f"touch '{marker}'"},
                      [tmp_path])
    assert run_plan(p, _cfg(tmp_path), Output(), dry_run=True) == 0
    assert not marker.exists()
    assert "touch" in capsys.readouterr().out  # source shown for review


def test_exec_permissions_enforced(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.permissions["exec_script"] = False
    p = plan_from_llm({"kind": "script", "source": "echo hi"}, [tmp_path])
    assert run_plan(p, cfg, Output(), input_fn=lambda _: "y") == 2
    cfg.permissions["exec_oneliner"] = False
    p = plan_from_llm({"kind": "oneliner", "command": "echo hi"}, [tmp_path])
    assert run_plan(p, cfg, Output(), input_fn=lambda _: "y") == 2


def test_notes_context_local_backend_only(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Ansible.md").write_text("# Ansible\nUse handlers for restarts.\n")
    cfg = _cfg(tmp_path)
    cfg.vaults = [vault]
    reply = json.dumps({"kind": "oneliner", "command": "true"})
    fake = FakeBackend(reply)
    run_prompt("ansible handlers", [tmp_path], cfg, Output(), Session(id="t"),
               input_fn=lambda _: "y", backend=fake)
    assert "notes context" in fake.prompts[0]
    assert "[Ansible.md]" in fake.prompts[0]
    fake = FakeBackend(reply)
    run_prompt("ansible handlers", [tmp_path], cfg, Output(), Session(id="t"),
               input_fn=lambda _: "y", backend=fake,
               backend_override="openai")
    assert "notes context" not in fake.prompts[0]
