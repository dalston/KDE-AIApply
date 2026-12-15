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

## Planned — Slice 3, rest (Daemon, State & Extended Plugins)
- `daemon.py` (`aiad`, systemd `--user` unit, Unix socket / D-Bus /
  localhost HTTP-SSE, shared session state, approval queue, event stream)
- Full `session_store.py` (daemon-shared, diffs, audit log)
- `plugins/getent.py`, `plugins/doc_exporter.py` (PDF/MD/ODT/DOCX/TXT)
- Stubs for these plugins already exist in `src/ai_apply/plugins/`.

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
