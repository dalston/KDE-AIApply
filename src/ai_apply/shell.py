"""aia shell: the default interface when no prompt is given.

An AI-shell REPL with:
- ``/`` commands to configure the session (/model, /think, /verbose,
  /auto-approve, /dry-run, /backend, /status, /help, /exit) and to run
  plugin commands (/notes, /clip, /getent, /whoami, /export, /doctor).
- ``@{filename}`` references: type ``@`` and an inline completion menu
  (neovim-style) offers paths; Tab accepts the selected item,
  Ctrl-N/Ctrl-P or arrows move, Enter accepts/submits, Esc closes.
  Accepted files are included as context and as targets.
- Readline editing: vi mode by default (Esc = normal mode), emacs
  selectable; ``set editing-mode`` / ``set history-size`` honoured
  from ~/.inputrc, bash-like appended history file.
- ``/`` at line start opens the same menu for slash commands.

Zero dependencies: the line editor is a small raw-terminal state
machine (pure and unit-tested); piped stdin falls back to plain
line reading so the shell stays scriptable.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .agent import run_prompt
from .config import Config, parse_bool
from .output import BOLD, CYAN, DIM, MAGENTA, Output
from .session_store import Session, SessionStore

SLASH_COMMANDS: dict[str, str] = {
    "/help": "show this help",
    "/status": "show session configuration",
    "/config": "same as /status",
    "/model": "/model [name] -- show or set the model",
    "/endpoint": "/endpoint [name] -- list endpoints or switch (local|z2|custom)",
    "/backend": "/backend [name] -- legacy alias for /endpoint",
    "/think": "/think [true|false] -- model thinking (default false)",
    "/verbose": "/verbose [true|false] -- coloured detail output",
    "/auto-approve": "/auto-approve [true|false] -- skip approval gate",
    "/dry-run": "/dry-run [true|false] -- preview plans, execute nothing",
    "/notes": "/notes search|read|tags|backlinks|context ...",
    "/clip": "/clip get|set [text]|status",
    "/getent": "/getent <database> [key]",
    "/whoami": "current user + groups",
    "/export": "/export <input> <output> [--force]",
    "/doctor": "environment checks",
    "/tools": "model-callable tools (built-in + MCP)",
    "/mcp": "configured MCP servers + their tools",
    "/session": "show session id",
    "/mode": "/mode [vi|emacs] -- readline editing mode (default vi)",
    "/steps": "/steps [n] -- agent loop max rounds",
    "/history": "show recent shell history",
    "/stream": "/stream [true|false] -- stream tokens as they arrive",
    "/context": "show conversation context carried into prompts",
    "/forget": "clear conversation context (history file untouched)",
    "/daemon": "/daemon [status|start|stop] -- aiad shared service",
    "/clear": "clear the screen",
    "/exit": "leave the shell",
    "/quit": "leave the shell",
}
_AT_REF = re.compile(r"@\{([^}]+)\}|@([^\s@]+)")
_TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text", ".org", ".rst",
                  ".py", ".sh", ".toml", ".json", ".yaml", ".yml",
                  ".csv", ".tsv", ".rules", ".ledger", ".journal",
                  ".ini", ".cfg", ".log"}


# -- completion (pure) ------------------------------------------------------
def complete_slash(prefix: str) -> list[str]:
    return [name for name in SLASH_COMMANDS if name.startswith(prefix)]


def complete_path(prefix: str, cwd: Path | None = None,
                  limit: int = 12) -> list[str]:
    """Path candidates for an @-token prefix, dirs first, /-suffixed."""
    cwd = cwd or Path.cwd()
    expanded = os.path.expanduser(prefix)
    if "/" in expanded:
        dirpart, base = expanded.rsplit("/", 1)
        directory = Path(dirpart or "/")
        if not directory.is_absolute():
            directory = cwd / directory
        shown_dir = dirpart + "/"
    else:
        directory, base, shown_dir = cwd, expanded, ""
    if prefix.startswith("~/") and "/" not in prefix[2:]:
        directory, base, shown_dir = Path.home(), prefix[2:], "~/"
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return []
    matches = []
    for entry in sorted(entries, key=lambda e: (not e.is_dir(), e.name.lower())):
        if entry.name.startswith(".") and not base.startswith("."):
            continue
        if entry.name.lower().startswith(base.lower()):
            suffix = "/" if entry.is_dir() else ""
            matches.append(f"{shown_dir}{entry.name}{suffix}")
    return matches[:limit]


def expand_at_refs(line: str, cfg: Config,
                   cwd: Path | None = None) -> tuple[str, list[Path], list[str]]:
    """Resolve @{path}/@path refs into targets + a context block.

    Returns (prompt, targets, errors). Missing or out-of-scope refs are
    reported, never silently dropped.
    """
    cwd = cwd or Path.cwd()
    targets: list[Path] = []
    blocks: list[str] = []
    errors: list[str] = []
    for match in _AT_REF.finditer(line):
        raw = match.group(1) or match.group(2)
        path = Path(os.path.expanduser(raw))
        if not path.is_absolute():
            path = cwd / path
        real = Path(os.path.realpath(path))
        if not real.exists():
            errors.append(f"@{raw}: not found")
            continue
        if not cfg.is_allowed(real):
            errors.append(f"@{raw}: outside allowed scope")
            continue
        targets.append(real)
        if real.is_file() and real.suffix.lower() in _TEXT_SUFFIXES:
            try:
                text = real.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                errors.append(f"@{raw}: {exc}")
                continue
            blocks.append(f"[{real.name}]\n{text[:4000]}")
    prompt = line
    if blocks:
        prompt += "\n\n--- attached files ---\n" + "\n\n".join(blocks)
    return prompt, targets, errors


# -- line editor (pure state machine) ---------------------------------------
class LineEditor:
    """Buffer + cursor + history + inline completion menu.

    feed() takes a character or a named key (ENTER, TAB, SHIFT_TAB,
    ESC, BACKSPACE, DELETE, LEFT, RIGHT, HOME, END, UP, DOWN,
    CTRL_A/B/C/D/E/F/K/N/P/U/W, ALT_B/D/F) and returns
    'submit' | 'cancel' | 'eof' | None.

    TAB accepts the selected menu item; CTRL_N/CTRL_P (and arrows)
    move the selection, or walk history when no menu is open.
    Editing follows readline: vi mode (default; ESC for normal mode
    with h/l/j/k, b/w/e, 0/$, x, D, dd, u, i/a/A/I) or emacs mode.
    """

    def __init__(self, cwd: Path | None = None,
                 editing_mode: str = "vi") -> None:
        self.cwd = cwd or Path.cwd()
        self.editing_mode = "emacs" if editing_mode.startswith("e") else "vi"
        self.mode = "insert"  # vi: insert|normal; emacs: always insert
        self.buffer = ""
        self.cursor = 0
        self.history: list[str] = []
        self._hist_idx: int | None = None
        self.menu: list[str] = []
        self.menu_idx = 0
        self._token_start = 0
        self.result = ""
        self._undo: list[tuple[str, int]] = []
        self._pending = ""  # vi operator awaiting second key (d/c)

    # menu ---------------------------------------------------------------
    def _refresh_menu(self) -> None:
        before = self.buffer[:self.cursor]
        self.menu, self.menu_idx = [], 0
        if before.startswith("/") and " " not in before:
            self._token_start = 0
            self.menu = complete_slash(before)
            return
        match = re.search(r"@(\{[^}]*|[^\s@]*)$", before)
        if match:
            self._token_start = match.start()
            prefix = match.group(1).lstrip("{")
            self.menu = complete_path(prefix, self.cwd)

    def _accept_menu(self) -> bool:
        if not self.menu:
            return False
        choice = self.menu[self.menu_idx]
        token = self.buffer[self._token_start:self.cursor]
        if token in (choice, "@" + choice, "@{" + choice + "}"):
            return False  # already exact: Enter submits
        if token.startswith("/"):
            replacement = choice + " "
        elif " " in choice:
            replacement = "@{" + choice + "}"
        else:
            replacement = "@" + choice
        if replacement == token:
            return False
        self.buffer = (self.buffer[:self._token_start] + replacement
                       + self.buffer[self.cursor:])
        self.cursor = self._token_start + len(replacement)
        if not choice.endswith("/") and not replacement.endswith(" "):
            self.buffer = (self.buffer[:self.cursor] + " "
                           + self.buffer[self.cursor:])
            self.cursor += 1
        self._refresh_menu()
        return True

    # keys ---------------------------------------------------------------
    def feed(self, key: str) -> str | None:
        if key == "CTRL_C":
            self.buffer, self.cursor, self.menu = "", 0, []
            self.mode = "insert"
            return "cancel"
        if key == "CTRL_D":
            return "eof" if not self.buffer else None
        if key == "ENTER":
            if self.menu and self._accept_menu():
                return None
            self.result = self.buffer
            if self.buffer.strip() and \
                    (not self.history or self.history[-1] != self.buffer):
                self.history.append(self.buffer)
            self.buffer, self.cursor, self.menu = "", 0, []
            self._hist_idx = None
            self.mode = "insert"
            return "submit"
        if key == "TAB":
            if not self.menu:
                self._refresh_menu()
            self._accept_menu()
            return None
        if key == "SHIFT_TAB" and self.menu:
            self.menu_idx = (self.menu_idx - 1) % len(self.menu)
            return None
        if key == "ESC":
            if self.menu:
                self.menu = []
            elif self.editing_mode == "vi" and self.mode == "insert":
                self.mode = "normal"
                self.cursor = max(0, self.cursor - 1)
            return None
        if self.editing_mode == "vi" and self.mode == "normal":
            return self._feed_normal(key)
        if key in ("UP", "DOWN", "CTRL_P", "CTRL_N"):
            key = "UP" if key in ("UP", "CTRL_P") else "DOWN"
            if self.menu:
                step = -1 if key == "UP" else 1
                self.menu_idx = (self.menu_idx + step) % len(self.menu)
            elif self.history:
                if self._hist_idx is None:
                    self._hist_idx = len(self.history)
                self._hist_idx = max(0, min(len(self.history),
                                            self._hist_idx
                                            + (-1 if key == "UP" else 1)))
                self.buffer = (self.history[self._hist_idx]
                               if self._hist_idx < len(self.history) else "")
                self.cursor = len(self.buffer)
                self._refresh_menu()
            return None
        if key == "BACKSPACE" and self.cursor:
            self.buffer = self.buffer[:self.cursor - 1] + self.buffer[self.cursor:]
            self.cursor -= 1
        elif key == "DELETE" and self.cursor < len(self.buffer):
            self.buffer = self.buffer[:self.cursor] + self.buffer[self.cursor + 1:]
        elif key in ("LEFT", "CTRL_B"):
            self.cursor = max(0, self.cursor - 1)
        elif key in ("RIGHT", "CTRL_F"):
            self.cursor = min(len(self.buffer), self.cursor + 1)
        elif key == "ALT_B":
            self.cursor = len(re.sub(r"\S+\s*$", "",
                                     self.buffer[:self.cursor]))
        elif key == "ALT_F":
            match = re.match(r"\s*\S+", self.buffer[self.cursor:])
            self.cursor += len(match.group(0)) if match else 0
        elif key == "ALT_D":
            match = re.match(r"\s*\S+", self.buffer[self.cursor:])
            end = self.cursor + (len(match.group(0)) if match else 0)
            self.buffer = self.buffer[:self.cursor] + self.buffer[end:]
        elif key in ("HOME", "CTRL_A"):
            self.cursor = 0
        elif key in ("END", "CTRL_E"):
            self.cursor = len(self.buffer)
        elif key == "CTRL_K":
            self.buffer = self.buffer[:self.cursor]
        elif key == "CTRL_U":
            self.buffer, self.cursor = "", 0
        elif key == "CTRL_W":
            before = re.sub(r"\S+\s*$", "", self.buffer[:self.cursor])
            self.buffer = before + self.buffer[self.cursor:]
            self.cursor = len(before)
        elif len(key) == 1 and key.isprintable():
            self.buffer = (self.buffer[:self.cursor] + key
                           + self.buffer[self.cursor:])
            self.cursor += 1
        else:
            return None
        self._hist_idx = None
        self._refresh_menu()
        return None


    def _feed_normal(self, key: str) -> str | None:
        """Vi normal mode: motions, operators, back to insert."""
        if key in ("UP", "DOWN", "CTRL_P", "CTRL_N", "j", "k"):
            step = -1 if key in ("UP", "CTRL_P", "k") else 1
            if self.menu:
                self.menu_idx = (self.menu_idx + step) % len(self.menu)
            elif self.history:
                if self._hist_idx is None:
                    self._hist_idx = len(self.history)
                self._hist_idx = max(0, min(len(self.history),
                                            self._hist_idx + step))
                self.buffer = (self.history[self._hist_idx]
                               if self._hist_idx < len(self.history) else "")
                self.cursor = max(0, len(self.buffer) - 1)
            return None
        if self._pending:
            operator, self._pending = self._pending, ""
            if key == operator:  # dd / cc
                self._undo.append((self.buffer, self.cursor))
                self.buffer, self.cursor = "", 0
                if operator == "c":
                    self.mode = "insert"
            return None
        if key in ("d", "c"):
            self._pending = key
        elif key == "h":
            self.cursor = max(0, self.cursor - 1)
        elif key == "l":
            self.cursor = min(max(len(self.buffer) - 1, 0),
                              self.cursor + 1)
        elif key == "b":
            self.cursor = len(re.sub(r"\S+\s*$", "",
                                     self.buffer[:self.cursor]))
        elif key == "w":
            match = re.match(r"\S*\s+", self.buffer[self.cursor:])
            self.cursor = min(max(len(self.buffer) - 1, 0),
                              self.cursor + (len(match.group(0))
                                             if match else 0))
        elif key == "e":
            match = re.match(r".*?\S(?=\s|$)", self.buffer[self.cursor + 1:])
            self.cursor = min(max(len(self.buffer) - 1, 0),
                              self.cursor + 1
                              + (len(match.group(0)) - 1 if match else 0))
        elif key in ("0", "^"):
            self.cursor = 0
        elif key == "$":
            self.cursor = max(0, len(self.buffer) - 1)
        elif key == "x" and self.buffer:
            self._undo.append((self.buffer, self.cursor))
            self.buffer = (self.buffer[:self.cursor]
                           + self.buffer[self.cursor + 1:])
            self.cursor = min(self.cursor, max(len(self.buffer) - 1, 0))
        elif key == "D":
            self._undo.append((self.buffer, self.cursor))
            self.buffer = self.buffer[:self.cursor]
            self.cursor = max(0, len(self.buffer) - 1)
        elif key == "u" and self._undo:
            self.buffer, self.cursor = self._undo.pop()
        elif key == "i":
            self.mode = "insert"
        elif key == "a":
            self.mode = "insert"
            self.cursor = min(len(self.buffer), self.cursor + 1)
        elif key == "A":
            self.mode = "insert"
            self.cursor = len(self.buffer)
        elif key == "I":
            self.mode = "insert"
            self.cursor = 0
        elif key == "TAB":
            self._accept_menu()
        self._refresh_menu() if self.mode == "insert" else None
        return None


# -- readline config + history ----------------------------------------------
def readline_settings(cfg: Config) -> tuple[str, Path, int]:
    """(editing_mode, history_file, history_size) from readline config.

    Reads $INPUTRC or ~/.inputrc through the readline library and
    honours `set editing-mode vi|emacs` and `set history-size N`;
    aia config [shell] editing_mode/history_file and the vi default
    apply when inputrc is silent.
    """
    mode, size = cfg.editing_mode, 1000
    inputrc = Path(os.environ.get("INPUTRC", "~/.inputrc")).expanduser()
    try:
        import readline
        if inputrc.is_file():
            readline.read_init_file(str(inputrc))
    except (ImportError, OSError):
        pass
    if inputrc.is_file():
        for line in inputrc.read_text(encoding="utf-8",
                                      errors="replace").splitlines():
            match = re.match(r"\s*set\s+editing-mode\s+(vi|emacs)", line)
            if match:
                mode = match.group(1)
            match = re.match(r"\s*set\s+history-size\s+(\d+)", line)
            if match:
                size = int(match.group(1))
    history = cfg.history_file or (
        Path.home() / ".local" / "share" / "aia" / "history")
    return mode, history, size


def load_history(path: Path, size: int) -> list[str]:
    """Bash-like history via readline: read file, cap at size."""
    try:
        import readline
        readline.set_history_length(size)
        readline.clear_history()  # global list: start from the file
        if path.is_file():
            readline.read_history_file(str(path))
        return [item for i in range(readline.get_current_history_length())
                if (item := readline.get_history_item(i + 1))]
    except (ImportError, OSError):
        if path.is_file():
            return path.read_text(encoding="utf-8",
                                  errors="replace").splitlines()[-size:]
        return []


def append_history(path: Path, line: str) -> None:
    """Append one entry immediately, like bash histappend."""
    if not line.strip():
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        import readline
        readline.add_history(line)
        readline.append_history_file(1, str(path))
    except (ImportError, OSError):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


# -- shell ------------------------------------------------------------------
class Shell:
    def __init__(self, cfg: Config, out: Output, session: Session,
                 store: SessionStore,
                 handlers: dict[str, Callable[..., int]] | None = None,
                 backend: Any | None = None,
                 cwd: Path | None = None) -> None:
        self.cfg, self.out = cfg, out
        self.session, self.store = session, store
        self.handlers = handlers or {}
        self.backend = backend
        self.cwd = cwd or Path.cwd()
        self.dry_run = False
        mode, self.history_file, size = readline_settings(cfg)
        cfg.editing_mode = mode
        self.editor = LineEditor(cwd=self.cwd, editing_mode=mode)
        self.editor.history = load_history(self.history_file, size)

    # display ------------------------------------------------------------
    def status_lines(self) -> list[str]:
        cfg = self.cfg
        return [
            (f"endpoint: {cfg.endpoint_name}  model: {cfg.model}  "
             f"backend: {cfg.backend}"),
            (f"think: {str(cfg.think).lower()}  "
             f"verbose: {str(cfg.verbose).lower()}  "
             f"auto-approve: {str(cfg.auto_approve).lower()}  "
             f"dry-run: {str(self.dry_run).lower()}"),
            (f"session: {self.session.id}  "
             f"editing-mode: {self.cfg.editing_mode}  "
             f"max-steps: {self.cfg.max_steps}"),
            f"vaults: {cfg.existing_vaults or 'none'}",
        ]

    def banner(self) -> None:
        out = self.out
        out.line(out.paint("aia shell", BOLD, MAGENTA)
                 + out.paint("  /help for commands, @file to attach, "
                             "/exit to leave", DIM))
        for line in self.status_lines():
            out.verbose_line(line)

    # commands -----------------------------------------------------------
    def _toggle(self, name: str, current: bool, arg: str | None) -> bool:
        value = parse_bool(arg) if arg is not None else not current
        self.out.line(f"{name}: {str(value).lower()}")
        return value

    def handle_line(self, line: str) -> bool:
        """One input line; returns False when the shell should exit."""
        line = line.strip()
        if not line:
            return True
        append_history(self.history_file, line)
        if line.startswith("/"):
            return self._slash(line)
        prompt, targets, errors = expand_at_refs(line, self.cfg,
                                                 cwd=self.cwd)
        for error in errors:
            self.out.error(error)
        if errors and not targets and "@" in line:
            return True
        run_prompt(prompt, targets, self.cfg, self.out, self.session,
                   dry_run=self.dry_run, backend=self.backend)
        self.store.save(self.session)
        return True

    def _slash(self, line: str) -> bool:
        try:
            parts = shlex.split(line)
        except ValueError as exc:
            self.out.error(str(exc))
            return True
        command, args = parts[0].lower(), parts[1:]
        cfg, out = self.cfg, self.out
        try:
            if command in ("/exit", "/quit"):
                return False
            if command == "/help":
                for name, help_text in SLASH_COMMANDS.items():
                    out.line(f"{out.paint(name, CYAN):<28} {help_text}"
                             if not out.color else
                             f"{out.paint(name, CYAN)}  {help_text}")
                out.line("Type @ to attach a file (menu: Tab/arrows, "
                         "Enter accepts, Esc closes).")
            elif command in ("/status", "/config"):
                for text in self.status_lines():
                    out.line(text)
            elif command == "/model":
                if args:
                    cfg.model = args[0]
                out.line(f"model: {cfg.model}")
            elif command in ("/endpoint", "/backend"):
                if args:
                    try:
                        ep = cfg.select_endpoint(args[0])
                    except ValueError:
                        cfg.backend = args[0]  # legacy stub name
                        out.line(f"backend: {cfg.backend} "
                                 "(legacy; /endpoint lists endpoints)")
                    else:
                        from .lib.endpoint import endpoint_label
                        out.line(
                            f"endpoint: {ep.name} ({ep.type}, "
                            f"{endpoint_label(ep.base_url)}) "
                            f"model: {cfg.model} {ep.base_url}")
                        if endpoint_label(ep.base_url) != "loopback":
                            out.line("remote endpoint: notes/clipboard "
                                     "context withheld; needs "
                                     "network_llm = true")
                elif "endpoints" in self.handlers:
                    self.handlers["endpoints"]([])
                else:
                    out.line(f"endpoint: {cfg.endpoint_name} "
                             f"model: {cfg.model}")
            elif command == "/think":
                cfg.think = self._toggle("think", cfg.think,
                                         args[0] if args else None)
            elif command == "/verbose":
                cfg.verbose = self._toggle("verbose", cfg.verbose,
                                           args[0] if args else None)
                out.verbose = cfg.verbose
                out.color = cfg.verbose and "NO_COLOR" not in os.environ \
                    and not out.json_mode
            elif command in ("/auto-approve", "/yes"):
                cfg.auto_approve = self._toggle(
                    "auto-approve", cfg.auto_approve,
                    args[0] if args else None)
            elif command == "/dry-run":
                self.dry_run = self._toggle("dry-run", self.dry_run,
                                            args[0] if args else None)
            elif command == "/mode":
                if args and args[0].lower() in ("vi", "vim", "emacs"):
                    cfg.editing_mode = ("emacs" if args[0].lower() == "emacs"
                                        else "vi")
                    self.editor.editing_mode = cfg.editing_mode
                    self.editor.mode = "insert"
                out.line(f"editing-mode: {cfg.editing_mode}")
            elif command == "/steps":
                if args:
                    cfg.max_steps = max(1, int(args[0]))
                out.line(f"max-steps: {cfg.max_steps}")
            elif command == "/stream":
                cfg.stream = self._toggle("stream", cfg.stream,
                                          args[0] if args else None)
            elif command == "/context":
                from .lib.conversation import render_context
                block = render_context(self.session).strip()
                out.line(block or "(no conversation context yet)")
            elif command == "/forget":
                self.session.turns.clear()
                self.store.save(self.session)
                out.line("conversation context cleared")
            elif command == "/daemon":
                from .daemon.cli import daemon_command
                daemon_command(args[0] if args else "status")
            elif command == "/history":
                for i, entry in enumerate(self.editor.history[-20:], 1):
                    out.line(f"{i:4}  {entry}")
            elif command == "/session":
                out.line(f"session: {self.session.id} "
                         f"(resume with --resume {self.session.id})")
            elif command == "/clear":
                sys.stdout.write("\033[2J\033[H")
            elif command.lstrip("/") in self.handlers:
                handler = self.handlers[command.lstrip("/")]
                handler(args)
            else:
                close = [n for n in SLASH_COMMANDS
                         if n.startswith(command[:3])]
                out.error(f"unknown command {command}"
                          + (f"; did you mean {', '.join(close)}?"
                             if close else "; /help lists commands"))
        except (ValueError, PermissionError, FileNotFoundError,
                FileExistsError, RuntimeError) as exc:
            out.error(str(exc))
        return True

    # input loops ----------------------------------------------------------
    def run(self) -> int:
        self.banner()
        if sys.stdin.isatty() and sys.stdout.isatty():
            return self._run_tty()
        for raw in sys.stdin:
            if not self.handle_line(raw):
                break
        return 0

    def _prompt(self) -> str:
        if self.cfg.editing_mode == "vi" and self.editor.mode == "normal":
            return self.out.paint("aia [N]> ", BOLD, CYAN)
        return self.out.paint("aia> ", BOLD, MAGENTA)

    def _prompt_width(self) -> int:
        return 9 if (self.cfg.editing_mode == "vi"
                     and self.editor.mode == "normal") else 5

    def _render(self, menu_lines: int) -> int:
        editor, out = self.editor, self.out
        sys.stdout.write("\r\033[K" + self._prompt() + editor.buffer)
        shown = 0
        for i, item in enumerate(editor.menu[:8]):
            label = item
            if item.startswith("/"):
                label = f"{item}  {SLASH_COMMANDS.get(item, '')}"
            style = (BOLD, CYAN) if i == editor.menu_idx else (DIM,)
            sys.stdout.write("\n\r\033[K" + out.paint(
                ("› " if i == editor.menu_idx else "  ") + label, *style))
            shown += 1
        for _ in range(max(menu_lines - shown, 0)):
            sys.stdout.write("\n\r\033[K")
            shown += 1
        if shown:
            sys.stdout.write(f"\033[{shown}A")
        width = self._prompt_width()
        sys.stdout.write(f"\r\033[{width + editor.cursor}C")
        sys.stdout.flush()
        return min(len(editor.menu), 8)

    def _run_tty(self) -> int:
        import termios
        import tty as tty_module
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        menu_lines = 0
        try:
            tty_module.setraw(fd)
            menu_lines = self._render(0)
            while True:
                key = self._read_key()
                action = self.editor.feed(key)
                if action == "submit":
                    sys.stdout.write("\r\n")
                    termios.tcsetattr(fd, termios.TCSADRAIN, saved)
                    try:
                        keep_going = self.handle_line(self.editor.result)
                    finally:
                        tty_module.setraw(fd)
                    if not keep_going:
                        break
                    menu_lines = self._render(0)
                elif action == "eof":
                    sys.stdout.write("\r\n")
                    break
                elif action == "cancel":
                    sys.stdout.write("^C\r\n")
                    menu_lines = self._render(0)
                else:
                    menu_lines = self._render(menu_lines)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        return 0

    @staticmethod
    def _read_key() -> str:
        import select
        char = os.read(sys.stdin.fileno(), 1).decode("utf-8", "replace")
        if char == "\x1b":
            ready, _, _ = select.select([sys.stdin], [], [], 0.05)
            if not ready:
                return "ESC"
            seq = os.read(sys.stdin.fileno(), 2).decode("utf-8", "replace")
            if seq and seq[0] not in "[O":
                # Alt+key: ESC followed by the key itself.
                return {"b": "ALT_B", "f": "ALT_F", "d": "ALT_D",
                        "\x7f": "CTRL_W"}.get(seq[0], "ESC")
            named = {"[A": "UP", "[B": "DOWN", "[C": "RIGHT", "[D": "LEFT",
                     "[H": "HOME", "[F": "END", "[Z": "SHIFT_TAB"}
            if seq in named:
                return named[seq]
            if seq == "[3":
                os.read(sys.stdin.fileno(), 1)  # trailing ~
                return "DELETE"
            return "ESC"
        return {"\r": "ENTER", "\n": "ENTER", "\t": "TAB",
                "\x7f": "BACKSPACE", "\x08": "BACKSPACE",
                "\x01": "CTRL_A", "\x02": "CTRL_B", "\x03": "CTRL_C",
                "\x04": "CTRL_D", "\x05": "CTRL_E", "\x06": "CTRL_F",
                "\x0b": "CTRL_K", "\x0e": "CTRL_N", "\x10": "CTRL_P",
                "\x15": "CTRL_U", "\x17": "CTRL_W"}.get(char, char)
