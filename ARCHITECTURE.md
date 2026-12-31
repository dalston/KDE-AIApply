# ARCHITECTURE — AI Apply (`aia` / `aiad`)

Optimised for vibe coding: small single-purpose modules, one
vocabulary (Events), contracts at package boundaries. Find the row
for what you are adding, touch only those files, add a test beside
the matching test file.

## Map

| Layer | Where | Contract |
|---|---|---|
| Libraries | `src/ai_apply/lib/` | `events`, `streaming`, `conversation`, `endpoint` (loopback privacy), `tool_loop` (model proposes, aia gates+executes). Frontend-agnostic, no printing. |
| Tools | `src/ai_apply/tools/` | `provider.py` (ToolProvider/ToolSpec/ToolRegistry), `mcp_client.py` (stdio JSON-RPC), `mcp_provider.py`, `shell_provider.py`. Built-ins + MCP share one registry; guides in `docs/`. |
| Core | `agent.py`, `planner.py`, `executor.py`, `router.py` | `run_prompt()` is the one entry: answer / write-file / plan-execute-observe loop. Intent guard + approval gate live here; never bypass. |
| Config/scope | `config.py` | TOML + env, permissions, home scope, sensitive paths. |
| Output | `output.py` | Badges/colours for terminals; `sink=` emits Events for daemon/GUI; `quiet=` events only. |
| Plugins | `src/ai_apply/plugins/` | Subclass `Plugin`, declare tools/permissions/risk, register in `default_registry()`. Permission check before work. |
| LLM endpoints | `src/ai_apply/llm/` + `lib/endpoints.py` | Named endpoints (local/z2/custom) resolve via the provider registry (`providers.py`: built-in ollama/openai + entry-point plugin types) to `generate`/`stream`/`chat_with_tools` (base.py). Standby never auto-routes; remote needs `network_llm`; notes context loopback-only. Hooks: `docs/plugin-hooks.md`. |
| Shell | `shell.py` | `/` commands + `@{file}` menu, readline vi/emacs. Slash command = one entry in `SLASH_COMMANDS` + one dispatch branch. |
| Daemon | `src/ai_apply/daemon/` | `protocol.py` (JSON lines, v1), `server.py` (aiad), `client.py` (frontends), `cli.py` (`aiad`, `aia daemon …`). |
| Sessions | `session_store.py` | JSON sessions: turns (conversation), working sets, audit. Shared by CLI/shell/daemon via session id. |
| CLI | `cli.py` | Flags + subcommands; `--daemon` routes a prompt through aiad. |

## Adding things

- **Plugin**: new file in `plugins/`, register in
  `plugins/__init__.py:default_registry()`, CLI subcommand in
  `cli.py` + slash command in `shell.py`, tests in `tests/`.
  Its tools reach the model automatically via BuiltinPluginProvider.
- **Tool provider / MCP server**: see `docs/adding-a-tool-plugin.md`
  and `docs/mcp-servers.md`. An MCP server is config only
  (`[mcp.servers.<name>]`); a built-in provider is one module
  implementing `ToolProvider`, registered in `tools/__init__.py`.
  Map + invariants: `docs/architecture-map.md`.
- **Endpoint**: config only (`[llm.endpoints.<name>]`, type
  ollama/openai). **New endpoint type**: factory
  `(cfg, endpoint) -> LLMBackend`, register in `llm/providers.py`
  or ship an `aia.endpoint_providers` entry point — no core change.
  Streaming optional — `lib.streaming` falls back to `generate`.
  Full hook map: `docs/plugin-hooks.md`.
- **Frontend** (GUI/Plasmoid/Dolphin): talk to aiad via
  `daemon/client.py` or the socket protocol directly. Render
  Events; answer `approval_input` by asking the human. Never
  execute plans in the frontend.
- **Slash command**: `SLASH_COMMANDS` entry + dispatch branch.
- **Config option**: field on `Config`, parse in `load_config`,
  document in `config.example.toml`, flag/slash toggle if user-facing.

## Invariants (do not break)

1. Read-only prompts answer; they never become executable plans.
2. Destructive plans need a destructive verb in the prompt
   (intent guard), even under `--auto-approve`.
3. Approval gate before every mutation; auto-approve still shows
   the card. Permissions/scope/dry-run always apply.
4. Trash by default; home scope; `~/.ssh`, `~/.gnupg`, `.git` excluded.
5. Notes/vault/clipboard context goes to loopback endpoints only
   (`lib/endpoint.py` parses base_url; backend names never decide).
   Private tools are hidden from remote endpoints entirely.
6. aiad socket 0600 same-user; audit log records prompts/approvals.

## Daemon protocol (v1)

JSON lines over `$XDG_RUNTIME_DIR/aia/aiad.sock`. Requests:
`ping`, `status`, `plugins`, `prompt` (streams Events, may ask
`approval_input`, ends `done`), `approval`, `shutdown`.
Full shapes: `daemon/protocol.py` docstring.
