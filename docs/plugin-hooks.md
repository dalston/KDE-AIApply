# Plugin hooks — the extension map (vibe-coding guide)

KDE AI Apply's core stays small and efficient; features plug in at
named hooks. Find the hook for what you're adding, touch only those
files, add a test beside the matching test file. Every hook below
exists today unless marked *proposed* (David approves proposals
individually before they're built — see ROADMAP.md).

## Hook map

| You want to add… | Hook | Where | Guide |
|---|---|---|---|
| A model server (Ollama, OpenAI-compatible, custom) | Named endpoint, config only | `[llm.endpoints.<name>]` | below |
| A new endpoint *type*/protocol | Endpoint provider factory | `llm/providers.py` registry or entry point | below |
| A tool the model can call (existing server) | MCP server, config only | `[mcp.servers.<name>]` | `docs/mcp-servers.md` |
| A tool the model can call (new code) | `ToolProvider` | `tools/provider.py`, register in `tools/__init__.py:build_registry()` | `docs/adding-a-tool-plugin.md` |
| A capability with permissions + CLI/slash surface | `Plugin` | `plugins/`, register in `plugins/__init__.py:default_registry()` | below |
| A shell command | Slash command | `shell.py:SLASH_COMMANDS` + one dispatch branch | ARCHITECTURE.md |
| A CLI subcommand | `main()` branch | `cli.py` (+ shell handler map) | ARCHITECTURE.md |
| A frontend (GUI/Plasmoid/Dolphin) | Daemon protocol client | `daemon/client.py`, render Events, answer approvals | ARCHITECTURE.md |
| Shared logic | Library | `lib/` (frontend-agnostic, no printing) | ARCHITECTURE.md |

Invariants every hook inherits (never bypass): approval gate before
mutation, intent guard, permissions/scope, Trash by default,
loopback-only private context, no secrets in config/repo/logs,
small modules (~120–250 lines, cap 300), tests with fakes.

## 1. Named endpoints (config only) — switchable AI servers

```toml
[llm]
default_endpoint = "local"        # local | z2 | any table below

[permissions]
network_llm = false               # must be true for remote endpoints

[llm.endpoints.z2]                # preset already exists; override freely
type = "ollama"
base_url = "http://100.79.108.89:11435"   # Steve's Z2 over Tailscale
model = "gpt-oss:20b"             # gpt-oss:120b also pulled there
enabled = false                   # standby (see rules below)

[llm.endpoints.gateway]           # any OpenAI-API-compatible server
type = "openai"
base_url = "https://llm.example.com/v1"   # /v1 optional
model = "some-model"
api_key_env = "GATEWAY_KEY"       # env var NAME; key never in config
# timeout_seconds / context_size / keep_alive: per-endpoint overrides
```

Switch: `aia --endpoint z2 "…"`, `/endpoint z2` in the shell,
`AIA_ENDPOINT=z2`, or `default_endpoint` above. `aia endpoints`
lists all with honest loopback/remote labels; `aia doctor` health-
checks the active one (Ollama: `GET /api/tags` — never `/api/version`,
which the Z2 blocks by design).

Rules (Dec 31, 2026):

- **Standby:** `enabled = false` endpoints are never auto-routed to
  (specialist) and never a fallback. Explicitly selecting one is
  the user's choice and works.
- **Remote gate:** a non-loopback endpoint needs
  `network_llm = true`. Data leaving the machine is always an
  explicit, recorded choice.
- **Privacy:** automatic notes/clipboard context and private tools
  go only to loopback Ollama-type endpoints, parsed from the URL —
  names never decide (`lib/endpoint.py`).
- Legacy `[llm] base_url/default_model/default_backend` and
  `[llm.remote_ollama]` / `[llm.openai]` tables keep working;
  `--backend` is a legacy alias for `--endpoint`.

## 2. Endpoint providers (new protocol/type)

Contract: a factory `(cfg, endpoint) -> LLMBackend`
(`llm/base.py`: `list_models`, `generate`, `stream`,
`chat_with_tools`; raise `ToolsUnsupportedError` to fall back to
JSON plans, `BackendNotConfigured` for setup problems).

In-process registration (tests, hosts):

```python
from ai_apply.llm.providers import register_endpoint_provider
register_endpoint_provider("mytype", lambda cfg, ep: MyBackend(cfg, ep))
```

Installed-package entry point (loaded lazily, only when an endpoint
names the type — installing never runs code by itself):

```toml
[project.entry-points."aia.endpoint_providers"]
mytype = "my_package.aia_provider:make_backend"
```

Then `type = "mytype"` works in `[llm.endpoints.<name>]` with no
core change. Routing, privacy, the network gate, tool loop, and
frontends all work off `EndpointConfig` + `LLMBackend` — the core
never branches on endpoint type outside `llm/providers.py`.
Worked test: `tests/test_endpoints.py::test_endpoint_provider_registry_plugin_type`.
Trust note: a provider package is code the user installed, like an
MCP server command in config — never auto-discover or auto-enable.

## 3. Tool providers + MCP (one registry)

Built-in plugins and MCP servers share `ToolRegistry`
(`tools/provider.py`): namespaced `<provider>__<tool>`, risk-driven
approval gate, `private_context=True` tools hidden from remote
endpoints. Add via MCP config (preferred) or a `ToolProvider`
module. Full guide + worked example: `docs/adding-a-tool-plugin.md`;
MCP: `docs/mcp-servers.md`. Verify with `aia tools` / `aia mcp`.

## 4. Plugins (capability + permissions + surface)

Subclass `Plugin` (`plugins/base.py`): declare `name`, `version`,
`risk_level`, `permissions_required`, `tools: list[ToolDef]`, and
`execute(tool, args, context)`. Register in
`plugins/__init__.py:default_registry()`. Effective permissions =
declared ∩ global `[permissions]`, unless `[plugins.<name>]`
overrides. Tools reach the model automatically via
`BuiltinPluginProvider`; add a CLI subcommand in `cli.py` and a
slash command in `shell.py` for a human surface. Existing examples:
`plugins/filesystem.py`, `knowledge_notes.py`, `plasma_clipboard.py`,
`getent.py`, `doc_exporter.py`.

## 5. Frontends (daemon protocol)

`aiad` speaks JSON-lines over a 0600 Unix socket
(`daemon/protocol.py`): `ping`, `status` (incl. active endpoint),
`plugins`, `prompt` (streams Events, may ask `approval_input`),
`approval`, `shutdown`. Frontends render Events and ask the human;
they never execute plans themselves. GUI/Plasmoid/Dolphin are
Slice 4 (ROADMAP.md).

## Proposed hooks (not built — approval first)

Entry-point discovery for tool providers/plugins, lifecycle hooks
(on_prompt/on_tool_call/on_approval), a D-Bus service + Plasma
integration surface, clipboard-history provider, and a settings
UI are on the proposal list in ROADMAP.md. Do not build them
without David approving the individual item.
