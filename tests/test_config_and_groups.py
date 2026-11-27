"""Config loading, env overrides, scope checks, INI group parsing."""
from pathlib import Path

import pytest

from ai_apply.config import Config, load_config
from ai_apply.target_resolver import parse_groups, select_groups


def test_parse_groups_default_and_named():
    text = "/tmp/a.log\n[logs]\n/var/log/*.log\n# comment\n\n[notes]\n~/n.md\n"
    groups = parse_groups(text)
    assert groups["default"] == ["/tmp/a.log"]
    assert groups["logs"] == ["/var/log/*.log"]
    assert groups["notes"] == ["~/n.md"]


def test_select_groups_all_and_one():
    groups = {"default": ["a"], "logs": ["b"], "notes": ["c"]}
    assert select_groups(groups, None) == ["a", "b", "c"]
    assert select_groups(groups, ["logs"]) == ["b"]
    with pytest.raises(ValueError):
        select_groups(groups, ["nope"])


def test_config_defaults_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.model == "qwen2.5:7b"
    assert cfg.backend == "ollama_local"
    assert cfg.has_permission("fs_read")
    assert not cfg.has_permission("network_llm")


def test_config_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AIA_MODEL", "llama3:8b")
    monkeypatch.setenv("AIA_VERBOSE", "1")
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.model == "llama3:8b"
    assert cfg.verbose


def test_config_file_permissions(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("[permissions]\nfs_delete = false\nnetwork_llm = true\n")
    cfg = load_config(cfg_file)
    assert not cfg.has_permission("fs_delete")
    assert cfg.has_permission("network_llm")


def test_scope_excludes_ssh(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = [tmp_path / ".ssh"]
    assert not cfg.is_allowed(tmp_path / ".ssh" / "id_ed25519")
    assert cfg.is_allowed(tmp_path / "notes.md")
    assert not cfg.is_allowed(Path("/etc/passwd"))
