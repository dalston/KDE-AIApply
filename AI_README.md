# AI_README — AI Apply (`aia`)

## 1. Vision & Architecture
Local-first, general-purpose agentic assistant for a KDE Plasma 6
workstation (Wayland). One shared headless daemon (`aiad`, Slice 3) +
four frontends (CLI — built in Slice 1+2; Qt6 GUI, Plasma 6 Plasmoid,
Dolphin service menu — planned Slice 4), all sharing session state,
approval queue, plugin registry and event stream. The LLM is strictly
a planner/proposer; `aia` validates paths, checks permissions, enforces
scope, and requires explicit approval for mutations/scripts.

No job-application features exist in this project, by design.

## 2. Specifications
### CLI flags
`aia [prompt] [targets...]`; `--list-file`, `--group` (repeatable),
`--resume <id>`, `--verbose`/`-v`, `--json`, `--dry-run`, `--model`,
`--endpoint` (`--backend` legacy alias), `--local`, `--config`,
`--version`, `--gui` (planned).
Subcommands: `aia list`, `aia search <pattern>`, `aia doctor`,
`aia endpoints`,
`aia tools`, `aia mcp` (model-callable tool registry).
REPL when no prompt is given. Stdin is piped into the prompt.

### INI list syntax
One target/pattern per line; `#` comments; blank lines ignored; lines
under `[group_name]` belong to that group; `--group` selects groups,
omitted runs all. Resolved paths are sorted and deduplicated.

### config.toml schema
See `config.example.toml`. Sections: `[llm]` (default endpoint/model,
base URL, keep-alive, context, timeout), `[llm.endpoints.<name>]`
(named switchable endpoints: presets `local` + `z2` standby, custom
Ollama or OpenAI-compatible; `api_key_env` names the key's env var),
legacy `[llm.remote_ollama]`/`[llm.openai]` tables,
`[routing]` (specialist backend/model), `[permissions]` (global),
`[plugins.<name>]` (explicit overrides), `[scope]` (allowed roots,
excluded paths, approval, trash), `[notes]` (vaults, notes dirs),
`[clipboard]` (Wayland preferred), `[daemon]`, `[tools]`
(tool calling + approval mode), `[mcp.servers.<name>]` (stdio MCP
servers, config-only integration; docs/mcp-servers.md).
Env overrides: `AIA_VERBOSE`, `AIA_DEBUG`, `AIA_CONFIG`, `AIA_MODEL`,
`AIA_ENDPOINT`. Plugin hooks map: `docs/plugin-hooks.md` (endpoint
providers incl. entry points, tool providers/MCP one registry,
plugins, slash/CLI, daemon frontends).

### Tool calling & MCP (Dec 20, 2026)
Action prompts run a tool-calling loop first when the backend
supports it (Ollama `/api/chat` tools): the model proposes calls,
aia gates (mutating) and executes locally, results feed back.
Built-in plugin tools and MCP server tools share one ToolProvider
registry (`src/ai_apply/tools/`), namespaced `<provider>__<tool>`.
Models without tool support fall back to JSON plans. Automatic
private context (vault/clipboard) is loopback-endpoint-only,
decided by parsing `base_url`, never by backend name.

### Permission inheritance matrix
Global permissions are the ceiling. A plugin's effective permissions are
its `permissions_required` intersected with the global set, unless the
user sets an explicit `[plugins.<name>]` override. Checks run before
planning or execution. Deletion requires `fs_delete`; scripts require
`exec_script`; remote backends require `network_llm`.

### One-liner vs temp script rules
Single standard command: BASH one-liner. Multi-step logic, regex
transforms, bulk renames, loops, batch conversions: temp Bash (`.sh`,
chmod 0700) or Python script in `tempfile.mkdtemp(prefix="aia_")`,
cleaned up after success, kept on failure or with `--verbose`.

### Dolphin & Plasma 6 widget setup
Planned Slice 4 (see ROADMAP.md). Dolphin: `aia-dolphin.desktop`
service menu (`%U`). Plasmoid: KF6 `metadata.json` + `main.qml`,
drag-and-drop with quick presets, click-to-browse fallback.

## 3. Requirements
Linux / KDE Plasma 6 (Wayland), Python 3.11+, Ollama on localhost:11434
for LLM tasks (local-only commands work without it), optional `ripgrep`
(faster search; Python fallback otherwise), `gio` for Trash,
`wl-copy`/`wl-paste` for clipboard (Slice 3). GUI (Slice 4): PySide6.

## 4. Vibe-Coding & Quality Guidelines
- Small single-responsibility modules: target 100–250 lines per file,
  split at ~300 lines.
- Strict typing (`typing` / dataclasses), clean dependency injection,
  strict error boundaries, deterministic state handling.
- No-prose CLI standard: badges + summary metrics
  (`scanned`, `planned`, `applied`, `skipped`, `failed`, `elapsed`).
- `pytest` suite: group parsing, glob/list resolution, permission
  inheritance, router/plugin selection, approval gate, session workflows.
- Safety first: approval gate, Trash by default, scope allowlist,
  no secrets in config or the repo, no tokens in chat or commits.
