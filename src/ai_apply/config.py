"""TOML config loader, env overrides, permissions and scope checks.

Config path: ``~/.config/aia/config.toml`` (or ``$AIA_CONFIG``).
Safe defaults apply when no file exists, so the CLI works out of the box.
Secrets are never read from config; remote backends use env vars only.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from .lib.endpoints import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    EndpointConfig,
    build_endpoints,
    default_endpoints,
)

__all__ = ["Config", "EndpointConfig", "McpServerConfig",
           "default_endpoints", "load_config", "parse_bool"]


DEFAULT_PERMISSIONS: dict[str, bool] = {
    "fs_read": True, "fs_write": True, "fs_create": True, "fs_delete": True,
    "exec_oneliner": True, "exec_script": True,
    "clipboard_read": True, "clipboard_write": True,
    "system_lookup": True, "notes_read": True, "doc_export": True,
    "network_llm": False, "mcp_tools": True,
}

# Tool approval modes ([tools] approval, per-MCP-server override):
#   "mutating" (default) read-only tools run, everything else gates
#   "always"             every tool call gates, reads included
#   "never"              no gate (explicit user choice; card still shown)
APPROVAL_MODES = ("mutating", "always", "never")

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
class McpServerConfig:
    """One ``[mcp.servers.<name>]`` table: a stdio MCP server.

    ``command`` is an argv list (a plain string in TOML becomes one
    element -- no shell splitting, ever). ``env`` values may reference
    ``${VAR}`` from the process environment so secrets stay out of the
    config file. ``approval`` overrides ``[tools] approval`` for this
    server; the tool lists name *unqualified* MCP tool names.
    """
    name: str
    command: list[str] = field(default_factory=list)
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    enabled: bool = True
    timeout_seconds: int = 30
    approval: str = ""  # "" = inherit [tools] approval
    auto_approve_tools: list[str] = field(default_factory=list)
    always_approve_tools: list[str] = field(default_factory=list)

    @property
    def argv(self) -> list[str]:
        return [*self.command, *self.args]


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
    tools_enabled: bool = True  # model tool-calling path ([tools] enabled)
    tools_approval: str = "mutating"
    mcp_servers: dict[str, McpServerConfig] = field(default_factory=dict)
    endpoints: dict[str, EndpointConfig] = field(
        default_factory=default_endpoints)
    endpoint_name: str = "local"  # active endpoint (see select_endpoint)
    raw: dict = field(default_factory=dict)

    def endpoint_for(self, name: str | None) -> EndpointConfig | None:
        """Endpoint by name (``ollama_local`` aliases ``local``), or None
        for legacy stub backends. ``local`` reflects current
        base_url/model so direct field edits stay honoured."""
        if not name:
            return None
        ep = self.endpoints.get(name)
        if ep is None and name == "ollama_local":
            ep = self.endpoints.get("local")
        if ep is None:
            return None
        if ep.name == "local" and self.endpoint_name == "local":
            # Direct base_url/model edits while local is active win;
            # after switching away, the stored local endpoint is kept
            # untouched so switching back restores it exactly.
            return replace(ep, base_url=self.base_url, model=self.model)
        return ep

    def active_endpoint(self) -> EndpointConfig | None:
        return self.endpoint_for(self.endpoint_name)

    def select_endpoint(self, name: str,
                        model: str | None = None) -> EndpointConfig:
        """Switch the active endpoint, syncing backend/base_url/model
        (and per-endpoint timeout/context/keep-alive when set).
        Explicit selection is the user's choice: standby endpoints
        work; the network_llm gate is enforced at load time."""
        ep = self.endpoint_for(name)
        if ep is None:
            raise ValueError(
                f"unknown endpoint: {name!r} "
                f"(have: {sorted(self.endpoints)}; "
                "add [llm.endpoints.<name>] to config.toml)")
        if self.endpoint_name == "local" and ep.name != "local":
            # Preserve any direct local edits before switching away.
            self.endpoints["local"] = replace(
                self.endpoints["local"],
                base_url=self.base_url, model=self.model)
        self.endpoint_name = ep.name
        self.backend = "ollama_local" if ep.name == "local" else ep.name
        self.base_url = ep.base_url
        if model:
            self.model = model
        elif ep.model:
            self.model = ep.model
        if ep.timeout_seconds:
            self.timeout_seconds = ep.timeout_seconds
        if ep.context_size:
            self.context_size = ep.context_size
        if ep.keep_alive:
            self.keep_alive = ep.keep_alive
        return self.active_endpoint() or ep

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


def _approval_mode(value: object, where: str) -> str:
    mode = str(value).strip().lower()
    if mode not in APPROVAL_MODES:
        raise ValueError(
            f"{where} must be one of {', '.join(APPROVAL_MODES)}; "
            f"got {value!r}")
    return mode


def _str_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]  # type: ignore[union-attr]


def _mcp_servers(mcp: dict) -> dict[str, McpServerConfig]:
    """Parse ``[mcp.servers.<name>]`` tables; bad shapes fail loudly
    at load time, not mid-conversation."""
    servers: dict[str, McpServerConfig] = {}
    for name, vals in (mcp.get("servers", {}) or {}).items():
        if not isinstance(vals, dict):
            raise ValueError(f"[mcp.servers.{name}] must be a table")  # noqa: TRY004
        approval = str(vals.get("approval", "")).strip().lower()
        if approval:
            approval = _approval_mode(approval,
                                      f"[mcp.servers.{name}] approval")
        servers[str(name)] = McpServerConfig(
            name=str(name),
            command=_str_list(vals.get("command")),
            args=_str_list(vals.get("args")),
            env={str(k): str(v)
                 for k, v in (vals.get("env", {}) or {}).items()},
            cwd=str(vals.get("cwd", "")),
            enabled=parse_bool(vals.get("enabled", True)),
            timeout_seconds=max(1, int(vals.get("timeout_seconds", 30))),
            approval=approval,
            auto_approve_tools=_str_list(vals.get("auto_approve_tools")),
            always_approve_tools=_str_list(vals.get("always_approve_tools")),
        )
    return servers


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
    cfg.endpoints = build_endpoints(llm, cfg.base_url, cfg.model)
    # default_endpoint wins; a default_backend naming an endpoint also
    # selects it. Legacy stub names keep working as backends.
    default_ep = str(llm.get("default_endpoint", "")).strip()
    if default_ep:
        cfg.select_endpoint(default_ep)
    elif cfg.endpoint_for(cfg.backend) is not None:
        cfg.select_endpoint(cfg.backend)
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
    tools = data.get("tools", {})
    cfg.tools_enabled = parse_bool(tools.get("enabled", True))
    cfg.tools_approval = _approval_mode(tools.get("approval", "mutating"),
                                        "[tools] approval")
    cfg.mcp_servers = _mcp_servers(data.get("mcp", {}))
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
    if endpoint := os.environ.get("AIA_ENDPOINT"):
        cfg.select_endpoint(endpoint)
    if model := os.environ.get("AIA_MODEL"):
        cfg.model = model
    if os.environ.get("AIA_MAX_STEPS"):
        cfg.max_steps = max(1, int(os.environ["AIA_MAX_STEPS"]))
    return cfg
