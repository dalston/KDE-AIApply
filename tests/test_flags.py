"""--auto-approve, coloured --verbose, --think=[bool] (default false)."""
import json

import pytest

from ai_apply.agent import run_prompt
from ai_apply.cli import build_parser, main
from ai_apply.config import Config, load_config, parse_bool
from ai_apply.executor import run_plan
from ai_apply.llm.ollama_local import OllamaLocalBackend
from ai_apply.output import Output
from ai_apply.planner import plan_from_llm
from ai_apply.session_store import Session


def test_parse_bool_and_flag_shapes():
    assert parse_bool("true") and parse_bool(True) and parse_bool("1")
    assert not parse_bool("false") and not parse_bool("off")
    with pytest.raises(ValueError):
        parse_bool("maybe")
    parser = build_parser()
    assert parser.parse_args(["x"]).think is None  # config default: false
    assert parser.parse_args(["x", "--think"]).think == "true"
    assert parser.parse_args(["--think=true", "x"]).think == "true"
    assert parser.parse_args(["--think=false", "x"]).think == "false"
    assert parser.parse_args(["-y", "x"]).auto_approve
    assert parser.parse_args(["--auto-approve", "x"]).auto_approve
    assert Config().think is False and Config().auto_approve is False


def test_think_from_config_and_env(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("[llm]\nthink = true\n")
    assert load_config(cfg_file).think is True
    monkeypatch.setenv("AIA_THINK", "false")
    assert load_config(cfg_file).think is False
    assert main(["--think=maybe", "doctor"]) == 2


def test_auto_approve_skips_gate_but_not_permissions_or_dry_run(tmp_path, capsys):
    marker = tmp_path / "ran"
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.auto_approve = True
    plan = plan_from_llm({"kind": "oneliner", "command": f"touch '{marker}'"},
                         [tmp_path])
    # input_fn that would explode if the gate asked anything
    code = run_plan(plan, cfg, Output(),
                    input_fn=lambda _: (_ for _ in ()).throw(AssertionError))
    assert code == 0 and marker.exists() and plan.decision == "y"
    assert "auto-approved" in capsys.readouterr().out
    cfg.permissions["exec_oneliner"] = False
    plan = plan_from_llm({"kind": "oneliner", "command": "true"}, [tmp_path])
    assert run_plan(plan, cfg, Output()) == 2  # permission still enforced
    cfg.permissions["exec_oneliner"] = True
    marker.unlink()
    plan = plan_from_llm({"kind": "oneliner", "command": f"touch '{marker}'"},
                         [tmp_path])
    assert run_plan(plan, cfg, Output(), dry_run=True) == 0
    assert not marker.exists()  # dry-run beats auto-approve


def test_verbose_is_coloured_and_no_color_and_json_are_not(capsys, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    out = Output(verbose=True)
    out.verbose_line("backend: ollama_local think=false")
    out.ok("done")
    captured = capsys.readouterr().out
    assert "\033[" in captured and "think=false" in captured
    monkeypatch.setenv("NO_COLOR", "1")
    Output(verbose=True).verbose_line("plain")
    assert "\033[" not in capsys.readouterr().out
    monkeypatch.delenv("NO_COLOR")
    Output(verbose=True, json_mode=True).ok("done")
    assert "\033[" not in capsys.readouterr().out


class _RecordingBackend:
    def __init__(self):
        self.kwargs = None

    def generate(self, prompt, model=None, **kwargs):
        self.kwargs = kwargs
        return json.dumps({"kind": "oneliner", "command": "true"})


def test_agent_passes_think_to_backend(tmp_path):
    cfg = Config()
    cfg.allowed_roots, cfg.excluded = [tmp_path], []
    cfg.vaults, cfg.notes_dirs = [], []
    cfg.auto_approve = True
    backend = _RecordingBackend()
    run_prompt("do a thing", [tmp_path], cfg, Output(), Session(id="t"),
               backend=backend)
    assert backend.kwargs == {"think": False}
    cfg.think = True
    run_prompt("do a thing", [tmp_path], cfg, Output(), Session(id="t"),
               backend=backend)
    assert backend.kwargs == {"think": True}


def test_ollama_payload_carries_think_and_retries_without_it(monkeypatch):
    cfg = Config()
    backend = OllamaLocalBackend(cfg)
    monkeypatch.setattr(backend, "_ensure_model", lambda model: None)
    payloads = []

    def fake_request(url, payload, timeout, base_url=""):
        payloads.append(payload)
        if "think" in payload:
            from ai_apply.llm.base import OllamaUnavailable
            raise OllamaUnavailable("HTTP 400: think not supported")
        return {"response": "ok"}

    monkeypatch.setattr("ai_apply.llm.ollama_local._request", fake_request)
    assert backend.generate("hi", think=True) == "ok"
    assert payloads[0]["think"] is True and "think" not in payloads[1]
    payloads.clear()
    backend.generate("hi")  # default false, still passed
    assert payloads[0]["think"] is False
