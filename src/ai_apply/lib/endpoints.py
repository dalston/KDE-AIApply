"""Named AI endpoints: presets, config parsing, standby semantics.

An endpoint is one switchable model server: ``local`` (workstation
Ollama), ``z2`` (Steve's Z2 Ollama over Tailscale, standby preset),
or any ``[llm.endpoints.<name>]`` table -- Ollama-native or any
OpenAI-API-compatible server. Secrets never live in config:
``api_key_env`` names the env var holding the key/token.

Standby rule (Dec 31, 2026): ``enabled=false`` endpoints are never
auto-routed to and never a fallback; explicitly selecting one
(--endpoint, /endpoint, default_endpoint, AIA_ENDPOINT) is the
user's choice and works. Remote (non-loopback) endpoints also need
the ``network_llm`` permission, enforced in llm/stubs.load_backend.
Data leaving the machine stays the user's explicit call.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from urllib.parse import urlparse

DEFAULT_MODEL = "qwen2.5:7b"
DEFAULT_BASE_URL = "http://localhost:11434"
# Steve's Z2 Ollama over Tailscale. Health/list is GET /api/tags --
# /api/version is blocked there by design; never probe it.
Z2_BASE_URL = "http://100.79.108.89:11435"
Z2_MODEL = "gpt-oss:20b"  # gpt-oss:120b also pulled there

_TYPE_ALIASES = {"ollama": "ollama", "openai": "openai",
                 "openai_compatible": "openai",
                 "openai-compatible": "openai", "custom": "openai"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


@dataclass
class EndpointConfig:
    """One named endpoint. ``type``: ollama (/api/*) or openai
    (/chat/completions). 0/"" numeric/string fields inherit [llm]."""
    name: str
    type: str = "ollama"
    base_url: str = DEFAULT_BASE_URL
    model: str = ""
    enabled: bool = True
    api_key_env: str = ""
    timeout_seconds: int = 0
    context_size: int = 0
    keep_alive: str = ""
    description: str = ""


def default_endpoints() -> dict[str, EndpointConfig]:
    """Presets, present unless config redefines the same name."""
    return {
        "local": EndpointConfig(
            name="local", type="ollama", base_url=DEFAULT_BASE_URL,
            model=DEFAULT_MODEL, enabled=True,
            description="workstation Ollama"),
        "z2": EndpointConfig(
            name="z2", type="ollama", base_url=Z2_BASE_URL,
            model=Z2_MODEL, enabled=False,
            description="Steve's Z2 Ollama over Tailscale (standby)"),
    }


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0", ""):
        return False
    raise ValueError(f"not a boolean: {value!r} (use true or false)")


def parse_endpoint(name: str, vals: dict, where: str) -> EndpointConfig:
    if not _NAME.match(name):
        raise ValueError(f"{where}: bad endpoint name {name!r}")
    raw_type = str(vals.get("type", "ollama")).strip().lower()
    if not re.match(r"^[a-z][a-z0-9_-]*$", raw_type):
        raise ValueError(f"{where} bad endpoint type {raw_type!r}")
    # Built-ins: ollama, openai. Other types come from endpoint
    # provider plugins (llm/providers.py); unknown types fail at
    # load time with the registered list, not here.
    base_url = str(vals.get("base_url", "")).strip().rstrip("/")
    if base_url:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(
                f"{where} base_url must be http(s)://host[:port][/path]; "
                f"got {base_url!r}")
    return EndpointConfig(
        name=name, type=_TYPE_ALIASES.get(raw_type, raw_type),
        base_url=base_url,
        model=str(vals.get("model", "")),
        enabled=_parse_bool(vals.get("enabled", True)),
        api_key_env=str(vals.get("api_key_env", "")),
        timeout_seconds=max(0, int(vals.get("timeout_seconds", 0))),
        context_size=max(0, int(vals.get("context_size", 0))),
        keep_alive=str(vals.get("keep_alive", "")),
        description=str(vals.get("description", "")),
    )


def build_endpoints(llm: dict, base_url: str,
                    model: str) -> dict[str, EndpointConfig]:
    """Presets + [llm.endpoints.*] + legacy remote tables.

    Legacy [llm.remote_ollama] / [llm.openai] become real endpoints
    only when enabled or given a base_url/model, so old configs with
    ``enabled = false`` stubs keep their exact old behaviour.
    """
    endpoints = default_endpoints()
    endpoints["local"] = replace(endpoints["local"],
                                 base_url=base_url, model=model)
    for legacy, etype, default_url in (
            ("remote_ollama", "ollama", ""),
            ("openai", "openai", "https://api.openai.com/v1")):
        vals = llm.get(legacy, {}) or {}
        if isinstance(vals, dict) and (
                _parse_bool(vals.get("enabled", False))
                or vals.get("base_url") or vals.get("model")):
            endpoints[legacy] = parse_endpoint(legacy, {
                "type": etype,
                "base_url": vals.get("base_url", default_url),
                "model": vals.get("model", ""),
                "enabled": vals.get("enabled", True),
                "api_key_env": vals.get(
                    "api_key_env",
                    "OPENAI_API_KEY" if etype == "openai" else ""),
            }, f"[llm.{legacy}]")
    tables = llm.get("endpoints", {}) or {}
    if not isinstance(tables, dict):
        raise ValueError("[llm.endpoints] must be a table of endpoints")  # noqa: TRY004
    for name, vals in tables.items():
        if not isinstance(vals, dict):
            raise ValueError(f"[llm.endpoints.{name}] must be a table")  # noqa: TRY004
        ep = parse_endpoint(str(name), vals, f"[llm.endpoints.{name}]")
        if not ep.base_url:
            raise ValueError(
                f"[llm.endpoints.{name}] needs base_url "
                "(e.g. http://localhost:11434 or https://host/v1)")
        endpoints[ep.name] = ep
    return endpoints
