# Architecture map (vibe-coding context)

One entry point, small modules, contracts at package boundaries.
Find the row for what you are adding; touch only those files; add a
test beside the matching test file. Target 120–250 lines per module,
cap 300 — split before you grow past it.

## Flow of a prompt

```
aia / shell / aiad
  -> agent.run_prompt()
       local-only (list/search/count) ......... no LLM
       read-only (summarize/what/...) ......... answer from context
       write-file ............................. generate, gate, write
       action:
         1. lib/tool_loop.py   model proposes tool calls;
                               registry resolves, gate approves,
                               providers execute locally
         2. JSON-plan loop     fallback when the backend/model has
                               no tool support (plan -> gate ->
                               execute -> observe)
```

## Map

| Layer | Where | Contract |
|---|---|---|
| Libraries | `src/ai_apply/lib/` | `events`, `streaming`, `conversation`, `endpoint` (loopback privacy), `tool_loop`. Frontend-agnostic, no printing. |
| Core | `agent.py`, `planner.py`, `executor.py`, `router.py` | `run_prompt()` is the one entry. Intent guard + approval gate live here; never bypass. |
| Tools | `src/ai_apply/tools/` | `provider.py` (ToolProvider/ToolSpec/ToolRegistry), `mcp_client.py`, `mcp_provider.py`, `shell_provider.py`. Built-ins and MCP share the registry. |
| Plugins | `src/ai_apply/plugins/` | Subclass `Plugin`, declare tools/permissions/risk, register in `default_registry()`. Exposed to the model via `BuiltinPluginProvider`. |
| LLM endpoints | `src/ai_apply/llm/` + `lib/endpoints.py` | Named endpoints (local/z2/custom) via provider registry (`providers.py`, entry-point plugin types); `supports_tools` advertises tool calling; standby never auto-routes; remote needs `network_llm`. |
| Config/scope | `config.py` | TOML + env, permissions, `[tools]`, `[mcp.servers.*]`, home scope, sensitive paths. |
| Output | `output.py` | Badges/colours; `sink=` emits Events for daemon/GUI; approval card renders plans and tool calls identically. |
| Shell/CLI | `shell.py`, `cli.py` | Slash command = `SLASH_COMMANDS` entry + handler; subcommand = one branch in `main()`. `aia tools` / `aia mcp` list the registry. |
| Daemon | `src/ai_apply/daemon/` | JSON-lines protocol v1 over a 0600 Unix socket; prompts run through `run_prompt`, approvals answered by the frontend. |
| Sessions | `session_store.py` | JSON sessions shared by CLI/shell/daemon via session id. |

## Invariants (do not break)

1. **Loopback privacy.** Automatic private context (vault excerpts,
   clipboard) goes only to a loopback model endpoint
   (`lib/endpoint.is_loopback_url` on the parsed `base_url`), whatever
   the backend is named. Private tools are hidden from remote
   endpoints, not merely gated. Labels never claim "local" for remote.
2. **Approval before mutation** — shell plans and tool calls alike.
   `--auto-approve` still shows the card; permissions/scope/dry-run
   always apply. Read-only tools may run ungated (configurable).
3. **Intent guard.** Destructive plans/tools need a destructive verb
   in the prompt, even under `--auto-approve`. Read-only prompts
   answer; they never become executable plans or tool calls.
4. **Model proposes, aia executes.** Validate every plan/tool call;
   unknown tools and malformed replies are reported, never run.
5. **Trash by default; home scope;** `~/.ssh`, `~/.gnupg`, `.git`
   excluded. No secrets in config or the repo.
6. **Graceful degradation.** No Ollama → local commands work. No tool
   support → JSON plans. Broken MCP server → reported, others work.

## Guides

- `docs/mcp-servers.md` — add/configure an MCP server (config only)
- `docs/plugin-hooks.md` — the full hook map (endpoints, providers, plugins, frontends)
- `docs/adding-a-tool-plugin.md` — write a ToolProvider, worked example
- `ARCHITECTURE.md` — daemon protocol + frontend recipes
- `AI_README.md` — vision, spec, quality guidelines
- `ROADMAP.md` — built vs planned, workstation checks still owed
