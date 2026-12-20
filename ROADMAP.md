# ROADMAP — AI Apply (`aia`)

General-purpose AI utility for a KDE Plasma 6 workstation.
No job-application features, by design.

## Built (Slice 1 — Foundation, Slice 2 — Core Engine & Local Ollama)
- `pyproject.toml`, `config.example.toml`, `.gitignore`, `install.sh`
- `config.py` (TOML + env overrides, permissions, scope)
- `target_resolver.py` (paths, globs, `--list-file`, INI `[group_name]`)
- `plugins/base.py` (plugin contract, permission inheritance)
- `plugins/filesystem.py` (search, read, stat, patch with diff, Trash)
- `llm/base.py`, `llm/ollama_local.py` (full, stdlib urllib)
- `llm/stubs.py` (ollama_remote, openai, gemini, grok — typed stubs)
- `router.py`, `planner.py`, `executor.py` (approval gate y/n/e/s),
  `output.py` (no-prose, metrics, `--json`), `agent.py`, `cli.py`
- `session_store.py` (minimal JSON sessions, `@last` / `@set1` working sets)
- `scripts/uninstall.sh`, `docs/license-suggestions.md`
- Tests: `tests/test_config_and_groups.py`, `test_target_resolver.py`,
  `test_permissions.py`, `test_router_and_plugins.py`,
  `test_session_workflows.py`

## Built (Slice 3, first half — notes + clipboard plugins, Dec 14, 2026)
- `plugins/knowledge_notes.py`: ranked search over Obsidian vaults + note
  dirs (frontmatter title/tags/aliases, inline `#tags`, headings,
  `[[wikilinks]]` backlinks), paginated read scoped to configured roots,
  tag counts, token-budgeted `context()` excerpts citing filenames.
  CLI: `aia notes search|read|tags|backlinks|context`
- `plugins/plasma_clipboard.py`: text clipboard, Wayland
  `wl-paste`/`wl-copy` first (stdin, never argv), Klipper D-Bus via
  `qdbus6`/`qdbus` next, `xclip`/`xsel` X11 fallback last; a failing
  backend falls through, none working names the package to install.
  CLI: `aia clip get|set|status`; `aia doctor` reports backends.
- Tests: `tests/test_notes_and_clipboard.py` (fake clipboard backends)
- Workstation-verified by David Dec 14, 2026: doctor, notes search/tags,
  clip set/get round-trip on real Plasma 6 / Wayland with his vault.

## Built (LLM script plans, Dec 14, 2026)
- Multi-step prompts now produce a real temp script from the LLM
  (`planner.plan_from_llm` validates oneliner/script replies; fences
  stripped, shebang + `set -euo pipefail` normalised, 20k-char review
  cap, destructive scan over command + script source).
- `exec_oneliner` / `exec_script` permissions enforced in the executor;
  `--dry-run` shows the full command/script and executes nothing;
  approval-gate edits rescan for destructive ops.
- Notes context (budgeted vault excerpts) is offered to the local
  Ollama backend only -- never to a remote/specialist backend.
- Tests: `tests/test_llm_script_plans.py` (fake backend; real Ollama
  script generation still needs a workstation check)

## Built (getent + doc_exporter plugins, Dec 14, 2026)
- `plugins/getent.py`: structured NSS lookups (passwd, group, hosts,
  services, protocols, networks) via the system `getent`, so SSSD/LDAP
  sources count; `shadow`/`gshadow` refused outright. CLI:
  `aia getent <database> [key]`, `aia whoami`.
- `plugins/doc_exporter.py`: md/txt/html export with zero dependencies
  (headings, lists, tables, code fences preserved, HTML escaped);
  pdf/odt/docx via pandoc when installed, named install hint when not.
  Atomic writes, no silent overwrite (`--force`), scope-checked paths.
  CLI: `aia export <input> <output> [--force]`; `aia doctor` reports
  getent/pandoc. No plugin stubs remain.
- Tests: `tests/test_getent_and_exporter.py`
- Flags (Dec 14, 2026): `--auto-approve`/`-y` skips the approval gate
  for every command/tool-call (permissions/scope/dry-run still apply);
  `--verbose` is coloured detail (`NO_COLOR` respected, `--json` clean);
  `--think[=bool]` (default false, `[llm] think`/`AIA_THINK` too) is
  passed to the harness (Ollama `think` in generate/stream/chat, with a
  retry-without-think if a model rejects it). Tests: `tests/test_flags.py`
- Answer mode + shell (Dec 14, 2026): read-only prompts
  (summarize/explain/what/how...) answer in prose from note/file
  context and never become plans; intent guard refuses destructive
  plans without a destructive verb in the prompt (the
  summarize->`gio trash` auto-approve failure). `aia` with no prompt
  opens the shell: `/` config/plugin commands with inline menu,
  `@{filename}` attachment with neovim-style completion menu
  (raw-terminal editor, piped stdin falls back to plain lines).
  Tests: `tests/test_answer_and_shell.py`
- Multi-step + editor (Dec 14, 2026): Tab accepts menu selection,
  Ctrl-N/Ctrl-P navigate; readline-backed vi (default)/emacs editing
  honouring ~/.inputrc, bash-like history file; write-file mode
  (hledger .rules from @100.csv) generating content behind the gate;
  agent loop with observations, done plans, failure repair, and one
  JSON repair retry. Tests: `tests/test_multistep_and_editor.py`

## Built (streaming + conversation + daemon, Dec 15, 2026)
- Streaming answer/write tokens (`lib/streaming.py`, `[llm] stream`,
  `--no-stream`, `/stream`); conversation context across turns and
  `--resume` (`lib/conversation.py`, `/context`, `/forget`).
- `lib/` libraries (events/streaming/conversation) + ARCHITECTURE.md
  map for vibe coding: plugin/backend/frontend recipes, invariants.
- `aiad` daemon (`daemon/` package): Unix socket JSON-lines protocol
  v1 (ping/status/plugins/prompt/approval/shutdown), shared sessions
  by id, plugin registry, approval gate answered by the frontend,
  event stream, audit log, 0600 socket. `aia daemon
  start|status|stop|install-unit`, `aia --daemon "prompt"`, `/daemon`,
  `packaging/systemd/aiad.service`. Tests:
  `tests/test_streaming_conversation_daemon.py`
- Still open from Slice 3: D-Bus/HTTP-SSE transports, session diffs.

## Built (tool calls + MCP + loopback privacy, Dec 20, 2026)
- Loopback privacy fix: automatic notes context gated on the parsed
  `base_url` host being loopback (`lib/endpoint.py`), not the backend
  name -- `ollama_local` at a Tailscale/LAN address is remote and gets
  no vault excerpts; labels say loopback/remote honestly. Private
  tools (notes, clipboard get) are hidden from remote endpoints.
- Tool calling wired into the agent loop (`lib/tool_loop.py`): Ollama
  `/api/chat` tools, model proposes, approval gate + local execution,
  results fed back; destructive intent guard and dry-run apply;
  models without tool support fall back to JSON plans. Streaming
  think-retry added (non-streaming already had it).
- MCP stdio integration as plugin architecture: `tools/provider.py`
  (ToolProvider/ToolSpec/ToolRegistry shared by built-ins and MCP),
  `tools/mcp_client.py` (stdlib JSON-RPC, paginated tools/list,
  timeouts, clean shutdown), `tools/mcp_provider.py` (namespacing,
  annotation risk, per-server/per-tool approval). Config:
  `[tools]`, `[mcp.servers.<name>]`. CLI: `aia tools`, `aia mcp`,
  `/tools`, `/mcp`; daemon plugins response carries qualified tools.
- Vibe-coding guides: `docs/architecture-map.md`,
  `docs/mcp-servers.md`, `docs/adding-a-tool-plugin.md`.
- Tests: `test_endpoint_privacy.py`, `test_tool_loop.py`,
  `test_mcp.py` (fake stdio server fixture -- real pipes/JSON-RPC,
  fake tools), `test_ollama_tools.py` (mock HTTP). NOT yet verified:
  live Ollama tool calling with a real model, and any real
  third-party MCP server -- both are workstation checks below.

## Workstation checks still owed
- Real Ollama model tool calling end to end (e.g. qwen2.5:7b /
  gpt-oss) incl. approval gate in CLI + shell + daemon.
- A real MCP server via config (e.g. filesystem server via npx):
  `aia mcp` discovery, one gated call, clean shutdown.
- Remote-endpoint privacy on the real setup: base_url at the Z2 over
  Tailscale, confirm no notes context / private tools offered.

## Planned — Slice 4 (KDE Plasma 6 GUI, Dolphin & Plasmoid)
- GUI (`aia --gui`, PySide6 — LGPL, free, no licence cost; PyQt6 is NOT
  a dependency), Markdown view with syntax highlighting and per-fence
  Copy buttons, picker dialog
- Dolphin service menu (`aia-dolphin.desktop`, `%U`)
- Plasma 6 Plasmoid (`metadata.json` + `main.qml`, drag-and-drop, presets)
- `aiad.service` systemd user unit
- Native Plasma notifications for background jobs / approvals

## Planned — Packaging
- AppImage for easy portability (deferred; for now venv + `pip install -e .`)
- `aia init` wizard (config, Ollama/PySide6/ripgrep checks, systemd unit)

## Future ideas (not in initial scope)
- Plugin infrastructure to farm tasks out to other local and/or remote
  agentic AIs (local Ollama agents, remote agents) — architecture should
  leave a clean slot for this, but it is not built in Slices 1–4.
- Remote LLM backends (implement the stubs in `llm/stubs.py` when wanted).

## Full 4-surface vision (preserved from the master prompt)
One daemon (`aiad`) + four frontends (CLI, Qt6 GUI, Plasma 6 Plasmoid,
Dolphin service menu) sharing session state, approval queue, plugin
registry and event stream, with the LLM strictly as planner/proposer.
