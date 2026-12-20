# MCP servers in aia

aia speaks the [Model Context Protocol](https://modelcontextprotocol.io)
over **stdio**: it launches the server as a child process and talks
JSON-RPC 2.0 (newline-delimited) on its stdin/stdout. Adding a server
is config only — no code, no rebuild.

## Add a server (2 minutes)

Add one table per server to `~/.config/aia/config.toml`:

```toml
[mcp.servers.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "~/Documents"]
```

Then check what the model will see:

```bash
aia mcp      # configured servers + discovered tools (starts, then stops them)
aia tools    # every model-callable tool: built-ins + MCP, with gate info
```

Tools appear namespaced as `mcp_<server>__<tool>`
(e.g. `mcp_filesystem__read_file`), so servers never collide with
each other or with built-ins. Discovery is lazy: a server starts on
first use in a run and is shut down when the run ends. A server that
fails to start is reported and skipped; everything else keeps working.

## Options

| Key | Default | Meaning |
|---|---|---|
| `command` | — (required) | Executable; a string or argv list. Never shell-split. |
| `args` | `[]` | Argument list. |
| `env` | `{}` | Extra environment. `${VAR}` resolves from your environment — keep secrets there, not in the file. |
| `cwd` | current dir | Working directory (`~` expands). |
| `enabled` | `true` | `false` parks the server without deleting config. |
| `timeout_seconds` | `30` | Per-request timeout; a hung server errors, never wedges aia. |
| `approval` | inherit | `mutating` / `always` / `never` for this server. |
| `auto_approve_tools` | `[]` | Unqualified tool names that skip the gate. |
| `always_approve_tools` | `[]` | Unqualified tool names that always gate. |

Global switches: `[tools] enabled/approval` and the `mcp_tools`
permission in `[permissions]`.

## Approval & risk

MCP tools are other people's code, so they are **mutating by default**
and pass the same approval gate as shell plans (card shows the exact
tool + arguments). A server annotating a tool `readOnlyHint: true`
earns read-only treatment (runs without the gate in `mutating` mode);
`destructiveHint: true` marks it destructive, which additionally
requires a destructive verb in your prompt. Per-server/per-tool
config above always wins over hints. `--dry-run` previews and
executes nothing; `--auto-approve` skips the gate but still shows
the card.

## Privacy

Tool *results* go back to the model endpoint. Automatic private
context (vault excerpts, clipboard) is a separate path and is only
ever sent to a loopback endpoint — see `docs/architecture-map.md`.
But an MCP tool you approve can return whatever it can read, so treat
approving a call like approving a shell command, especially when
`base_url` points at a LAN/Tailscale Ollama.

## Troubleshooting

- `aia mcp` shows `tool provider unavailable: mcp_<name>: ...` — the
  message includes the server's stderr tail. Usually: command not on
  `PATH` (use an absolute path), missing runtime (`npx`/`uvx`), or
  the server needs an env var.
- Server hangs: it is killed after `timeout_seconds` per request.
- Tools missing: check `enabled`, the `mcp_tools` permission, and
  `[tools] enabled`.

## Implementation notes (for extenders)

`src/ai_apply/tools/mcp_client.py` is a stdlib-only client
(`initialize` → `tools/list` paginated → `tools/call`); no `mcp` SDK
dependency. `mcp_provider.py` adapts a server to the shared
`ToolProvider` interface. Resources/prompts/sampling and HTTP
transports are deliberately not implemented yet — add them in the
client, not in the agent loop. Tests use a fake stdio server
(`tests/fixtures/fake_mcp_server.py`); a real-server check on the
workstation is still owed (ROADMAP.md).
