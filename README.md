#AI Apply (`aia`) — Slice 1+2, CLI first

Local-first, general-purpose agentic assistant for a KDE Plasma 6
workstation. **General workstation use only — no job-application features.**

Built: Slice 1 (Foundation) + Slice 2 (Core Engine & Local Ollama) +
notes/clipboard plugins (Slice 3, first half).
Planned, not built: daemon, GUI, Plasmoid, Dolphin menu — see `ROADMAP.md`.

## What works now
- `aia` CLI: direct targets, globs, `--list-file`, INI `[group_name]` lists,
  `--group`, stdin piping, `--resume`, `--dry-run`, `--verbose`, `--json`
- Local-only fast path (no LLM needed): `aia list`, `aia search <pattern>`,
  `aia count`, `aia doctor`
- Switchable named AI endpoints: local Ollama
  (`http://localhost:11434`, `qwen2.5:7b`), Steve's Z2 Ollama over
  Tailscale (standby preset), and any custom Ollama or
  OpenAI-API-compatible endpoint (`--endpoint`, `/endpoint`,
  `aia endpoints`); remote endpoints need `network_llm = true`
- LLM plans: one-liners for single commands, full temp Bash/Python
  scripts for multi-step work (bulk renames, batch transforms) --
  validated, destructive-scanned, shown in full at the approval gate;
  `--dry-run` previews the exact script and executes nothing
- Approval gate before any mutation/script/deletion (`y`/`n`/`e`/`s`);
  deletions go to XDG Trash; scope defaults to home, excluding
  `~/.ssh`, `~/.gnupg`, `.git` and similar paths.
  `--auto-approve`/`-y` skips the gate for every command/tool-call
  (card still shown; permissions/scope still apply, `--dry-run` still
  executes nothing)
- `--verbose`/`-v`: coloured detail (backend, think, targets, executing
  command); `NO_COLOR` disables colour, `--json` never emits ANSI
- `--think[=true|false]`: passed to the model harness (Ollama `think`),
  default `false`; also `[llm] think` in config or `AIA_THINK`.
  Bare `--think` means true -- put it after the prompt or use `--think=true`
- Read-only prompts answer, never execute: `aia "summarize my notes
  on ansible" ~/Documents/notes` gathers matching note excerpts and
  replies in prose citing filenames. An intent guard also refuses
  destructive plans the prompt never asked for, so `--auto-approve`
  cannot turn a benign request into a deletion
- Shell (default with no prompt, or `aia shell`): `/` commands to
  configure the session (`/model`, `/think`, `/verbose`,
  `/auto-approve`, `/dry-run`, `/status`, `/help`, `/exit`) and run
  plugins (`/notes`, `/clip`, `/getent`, `/export`, `/doctor`);
  `@{filename}` attaches a file as context/target with a neovim-style
  inline completion menu (type `@`, Tab accepts the selected item,
  Ctrl-N/Ctrl-P or arrows move, Enter accepts/submits, Esc closes).
  `/` opens the same menu for commands. Readline editing: vi mode by
  default (Esc = normal mode, prompt shows `[N]`), emacs selectable
  (`/mode`, `[shell] editing_mode`, or `set editing-mode` in
  ~/.inputrc, which also sets history-size); bash-like appended
  history at ~/.local/share/aia/history (`/history`)
- Write-file prompts generate content, not shell: `write an hledger
  .rules file for importing the @100.csv bank export` samples the CSV,
  shows the generated file, gates it, writes `100.rules` atomically
  (overwrite shown plainly on the card)
- Multi-step agent loop: plan -> gate -> execute -> observe output ->
  next step, until the model says done (`--max-steps`, `/steps`,
  default 5). Failed steps are fed back for a corrected attempt;
  malformed JSON gets one repair retry
- Tool calling (Dec 20, 2026): action prompts first run a tool loop
  (Ollama `/api/chat` tools) -- the model proposes calls to built-in
  plugin tools (filesystem, notes, clipboard, getent, exporter, gated
  shell one-liner) and MCP server tools, aia approves and executes
  locally. Read-only tools run ungated by default, mutating tools
  gate like shell plans (`[tools] approval`). Models without tool
  support fall back to JSON plans automatically. `aia tools` lists
  the registry
- MCP servers: add one `[mcp.servers.<name>]` table to config.toml
  (stdio command/args/env) and its tools appear namespaced
  `mcp_<server>__<tool>`, approval-gated per server/tool. No code.
  See `docs/mcp-servers.md`; `aia mcp` verifies discovery
- Loopback privacy: automatic vault/clipboard context is sent only
  when `base_url` actually points at loopback (localhost/127.0.0.1/
  ::1), whatever the backend is named -- a Tailscale/LAN Ollama gets
  no private context, and private tools are hidden from it.
  `aia doctor` shows the endpoint classification
- Session store with named working sets (`@last`, `@set1`) for
  multi-turn inspect-then-act
- Notes: `aia notes search <query>` (ranked, `#tag` terms work),
  `aia notes read|tags|backlinks|context` over the configured vaults
- Clipboard: `aia clip get|set|status` — Wayland `wl-copy`/`wl-paste`
  first, Klipper D-Bus next, X11 `xclip`/`xsel` only as fallback
- System lookup: `aia getent passwd|group|hosts|services|protocols|networks [key]`,
  `aia whoami` (structured output; shadow never exposed)
- Export: `aia export <input> <output>` — md/txt/html with no deps,
  pdf/odt/docx via pandoc when installed; `--force` to overwrite

## Workstation test (openSUSE Tumbleweed, Plasma 6, Wayland)
```bash
git clone https://github.com/dalston/KDE-AIApply.git
cd KDE-AIApply
./install.sh
aia --version
aia doctor
# Ollama (once, on the workstation):
#   sudo zypper install ollama   # or the Ollama install for Tumbleweed
#   systemctl --user start ollama   # or: ollama serve
#   ollama pull qwen2.5:7b
#   ollama list
aia list ~/Documents/notes
aia search TODO ~/Documents/notes --verbose
echo "hello" | aia "list files"
aia "search TODO" --list-file targets.txt --group notes
aia --resume <id> "search FIXME"   # after a search, @last holds the hits
aia --dry-run "list *.md" ~/Documents
aia notes search ansible
aia notes tags
aia clip status
echo "hello" | aia clip set
aia clip get
mkdir -p ~/aia-demo && touch ~/aia-demo/{a,b}.txt
aia --dry-run "rename all .txt files to .md" ~/aia-demo   # preview script
aia "rename all .txt files to .md" ~/aia-demo             # approve y/n/e/s
```

## Daemon (aiad)

```bash
aia daemon start          # or: aia daemon install-unit, then
                          # systemctl --user enable --now aiad
aia daemon status
aia --daemon "summarize my notes on ansible" ~/Documents/notes
aia daemon stop
```

One daemon, shared sessions/approvals/event stream for CLI, shell,
and future GUI/Plasmoid/Dolphin frontends. Answers stream token by
token (`--no-stream` to wait); follow-ups keep conversation context
(`/context`, `/forget` in the shell). See ARCHITECTURE.md.

## Config
Copy `config.example.toml` to `~/.config/aia/config.toml`.
Env overrides: `AIA_VERBOSE`, `AIA_DEBUG`, `AIA_CONFIG`, `AIA_MODEL`, `AIA_THINK`.
Default vaults: `~/Documents/notes/Artham`, `~/Documents/notes`
(missing paths are skipped silently).

## Uninstall
```bash
./scripts/uninstall.sh            # keeps config + session data
./scripts/uninstall.sh --yes-remove-data   # also removes them, with a prompt
```

## Licence
None chosen yet. See `docs/license-suggestions.md` (MIT recommended).

## Docs
- `docs/architecture-map.md` — module map, prompt flow, invariants
- `docs/mcp-servers.md` — add/configure an MCP server (config only)
- `docs/adding-a-tool-plugin.md` — write a tool provider, worked example
- `AI_README.md` — full vision, spec, and vibe-coding guidelines
- `ROADMAP.md` — what is built, what is planned, and the future ideas
  (daemon, GUI, Plasmoid, Dolphin, AppImage, farming tasks out to
  other agentic AIs)
