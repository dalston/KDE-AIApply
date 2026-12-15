"""TOML config loader, env overrides, permissions and scope checks.

Config path: ``~/.config/aia/config.toml`` (or ``$AIA_CONFIG``).
Safe defaults apply when no file exists, so the CLI works out of the box.
Secrets are never read from config; remote backends use env vars only.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "qwen2.5:7b"
DEFAULT_BASE_URL = "http://localhost:11434"

DEFAULT_PERMISSIONS: dict[str, bool] = {
    "fs_read": True, "fs_write": True, "fs_create": True, "fs_delete": True,
    "exec_oneliner": True, "exec_script": True,
    "clipboard_read": True, "clipboard_write": True,
    "system_lookup": True, "notes_read": True, "doc_export": True,
    "network_llm": False,
}

# Sensitive paths excluded from scope unless explicitly allowed in config.
DEFAULT_EXCLUDED = ["~/.ssh", "~/.gnupg", "~/.aws", "~/.config/aia", ".git"]


def parse_bool(value: object) -> bool:
    """Bool from TOML/env/CLI text: true/false, yes/no, on/off, 1/0."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0", ""):
        return False
    raise ValueError(f"not a boolean: {value!r} (use true or false)")


def default_config_path() -> Path:
    if env := os.environ.get("AIA_CONFIG"):
        return Path(env).expanduser()
    return Path.home() / ".config" / "aia" / "config.toml"


def default_data_dir() -> Path:
    return Path.home() / ".local" / "share" / "aia"


@dataclass
class Config:
    model: str = DEFAULT_MODEL
    backend: str = "ollama_local"
    base_url: str = DEFAULT_BASE_URL
    keep_alive: str = "5m"
    context_size: int = 8192
    timeout_seconds: int = 120
    verbose: bool = False
    debug: bool = False
    think: bool = False  # passed to the model harness (Ollama "think")
    auto_approve: bool = False  # --auto-approve: skip the y/n/e/s gate
    max_steps: int = 5  # agent loop: plan/execute/observe rounds
    stream: bool = True  # stream answer/write tokens as they arrive
    editing_mode: str = "vi"  # shell: "vi" (default) or "emacs"
    history_file: Path | None = None  # shell history (readline format)
    permissions: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_PERMISSIONS))
    plugin_overrides: dict[str, dict[str, bool]] = field(default_factory=dict)
    allowed_roots: list[Path] = field(default_factory=lambda: [Path.home()])
    excluded: list[Path] = field(default_factory=list)
    require_approval: bool = True
    delete_to_trash: bool = True
    vaults: list[Path] = field(default_factory=list)
    notes_dirs: list[Path] = field(default_factory=list)
    specialist_backend: str = ""
    specialist_model: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def existing_vaults(self) -> list[Path]:
        return [p for p in self.vaults if p.is_dir()]

    def is_allowed(self, path: str | Path) -> bool:
        """Scope check: canonical path must be under an allowed root and
        not under an excluded path. Symlinks are resolved via realpath."""
        try:
            real = Path(os.path.realpath(os.path.expanduser(str(path))))
        except (OSError, RuntimeError):
            return False
        if any(real == e or e in real.parents for e in self._excluded_resolved()):
            return False
        return any(real == r or r in real.parents for r in self.allowed_roots)

    def _excluded_resolved(self) -> list[Path]:
        out = []
        for item in self.excluded:
            p = item if item.is_absolute() else Path.home() / item
            out.append(Path(os.path.realpath(p)))
        return out

    def has_permission(self, name: str) -> bool:
        return bool(self.permissions.get(name, False))


def _resolve_list(values: list[str]) -> list[Path]:
    out = []
    for value in values:
        p = Path(os.path.expanduser(str(value)))
        if not p.is_absolute():
            p = Path.home() / p
        out.append(p)
    return out


def load_config(path: str | Path | None = None) -> Config:
    cfg_path = Path(path).expanduser() if path else default_config_path()
    data: dict = {}
    if cfg_path.is_file():
        with cfg_path.open("rb") as fh:
            data = tomllib.load(fh)
    cfg = Config(raw=data)
    llm = data.get("llm", {})
    cfg.model = llm.get("default_model", DEFAULT_MODEL)
    cfg.backend = llm.get("default_backend", "ollama_local")
    cfg.base_url = llm.get("base_url", DEFAULT_BASE_URL)
    cfg.keep_alive = llm.get("keep_alive", "5m")
    cfg.context_size = int(llm.get("context_size", 8192))
    cfg.timeout_seconds = int(llm.get("timeout_seconds", 120))
    cfg.think = parse_bool(llm.get("think", False))
    cfg.stream = parse_bool(llm.get("stream", True))
    perms = dict(DEFAULT_PERMISSIONS)
    perms.update({k: bool(v) for k, v in data.get("permissions", {}).items()})
    cfg.permissions = perms
    plugins = data.get("plugins", {})
    cfg.plugin_overrides = {
        name: {k: bool(v) for k, v in vals.items()}
        for name, vals in plugins.items() if isinstance(vals, dict)
    }
    scope = data.get("scope", {})
    cfg.allowed_roots = _resolve_list(scope.get("allowed_roots", ["~"]))
    cfg.excluded = _resolve_list(scope.get("excluded", DEFAULT_EXCLUDED))
    cfg.require_approval = bool(scope.get("require_approval_for_mutations", True))
    cfg.delete_to_trash = bool(scope.get("delete_to_trash", True))
    notes = data.get("notes", {})
    cfg.vaults = _resolve_list(notes.get("vaults", [
        "~/Documents/notes/Artham", "~/Documents/notes"]))
    cfg.notes_dirs = _resolve_list(notes.get("notes_dirs", ["~/.config/aia/notes"]))
    routing = data.get("routing", {})
    cfg.specialist_backend = str(routing.get("specialist_backend", ""))
    cfg.specialist_model = str(routing.get("specialist_model", ""))
    agent = data.get("agent", {})
    cfg.max_steps = max(1, int(agent.get("max_steps", 5)))
    shell = data.get("shell", {})
    mode = str(shell.get("editing_mode", "vi")).lower()
    cfg.editing_mode = "emacs" if mode.startswith("e") else "vi"
    if shell.get("history_file"):
        cfg.history_file = Path(str(shell["history_file"])).expanduser()
    # Env overrides win over file.
    if os.environ.get("AIA_VERBOSE") in ("1", "true", "yes"):
        cfg.verbose = True
    if os.environ.get("AIA_DEBUG") in ("1", "true", "yes"):
        cfg.debug = True
    if os.environ.get("AIA_THINK") is not None:
        cfg.think = parse_bool(os.environ["AIA_THINK"])
    if model := os.environ.get("AIA_MODEL"):
        cfg.model = model
    if os.environ.get("AIA_MAX_STEPS"):
        cfg.max_steps = max(1, int(os.environ["AIA_MAX_STEPS"]))
    return cfg
