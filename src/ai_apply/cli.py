"""Primary CLI (`aia`).

Usage:
    aia                                    # shell: / commands, @file menu
    aia shell                              # same, explicit
    aia "list *.md" [targets...]
    aia "summarize my notes on ansible" ~/Documents/notes  # answer, no plan
    aia "search TODO" --list-file targets.txt --group logs
    cat build.log | aia "extract failing targets"
    aia --resume <id> "delete the .bak ones from @last"
    aia search <pattern> [targets...]      # local, no LLM needed
    aia list [targets...]                  # local, no LLM needed
    aia notes search <query...>            # vaults/notes, no LLM needed
    aia notes read <path> | tags | backlinks <title...> | context <query...>
    aia clip get | set [text...] | status  # Plasma clipboard (Wayland first)
    aia getent <database> [key]            # passwd|group|hosts|services|...
    aia whoami                             # current user + groups
    aia export <input> <output> [--force]  # md|txt|html native, pdf|odt|docx via pandoc
    aia endpoints                          # named AI endpoints (local/z2/custom)
    aia tools                              # model-callable tools (built-in + MCP)
    aia mcp                                # configured MCP servers + their tools
    aia doctor                             # environment checks
    aia --gui                              # planned Slice 4, not built yet

Flags: --verbose/-v (coloured detail), --json, --dry-run, --model,
--endpoint NAME (local|z2|custom; --backend is its legacy alias),
--think[=true|false] (default false; passed to the model
harness, e.g. Ollama), --auto-approve/-y (skip the approval gate for
every command/tool-call; permissions and scope still apply),
--group, --list-file, --resume, --config.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import __version__
from .agent import run_prompt
from .config import Config, load_config, parse_bool
from .executor import run_plan
from .llm.base import ModelNotFoundError, OllamaUnavailable
from .output import Metrics, Output
from .planner import plan
from .plugins.doc_exporter import DocExporterPlugin
from .plugins.filesystem import FilesystemPlugin
from .plugins.getent import GetentPlugin
from .plugins.knowledge_notes import KnowledgeNotesPlugin
from .plugins.plasma_clipboard import ClipboardUnavailable, PlasmaClipboardPlugin
from .session_store import SessionStore
from .target_resolver import resolve_list_file, resolve_targets

NOT_BUILT = ("not built yet in Slice 1+2; planned in a later slice, "
             "see ROADMAP.md")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aia", description=(
        "aia: local-first general-purpose workstation assistant (CLI first)."))
    p.add_argument("prompt", nargs="?", help="what to do, in plain words")
    p.add_argument("targets", nargs="*", help="files, dirs or globs")
    p.add_argument("--version", action="store_true")
    p.add_argument("--gui", action="store_true", help="planned Slice 4")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="coloured detail output (backend, think, targets)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true",
                   help="show the exact command/script, execute nothing")
    p.add_argument("-y", "--yes", "--auto-approve", action="store_true",
                   dest="auto_approve",
                   help="auto-approve every command/tool-call, skipping "
                        "the y/n/e/s gate (permissions/scope still apply)")
    p.add_argument("--think", nargs="?", const="true", default=None,
                   metavar="BOOL",
                   help="pass think=true/false to the model harness "
                        "(Ollama); bare --think means true, default false")
    p.add_argument("--model", help="override default Ollama model")
    p.add_argument("--endpoint", metavar="NAME",
                   help="AI endpoint to use: local, z2, or a "
                        "[llm.endpoints.<name>] table (aia endpoints)")
    p.add_argument("--backend", help="legacy alias for --endpoint")
    p.add_argument("--group", action="append", default=[],
                   help="INI group from --list-file (repeatable)")
    p.add_argument("--list-file", help="file with one target/pattern per line")
    p.add_argument("--resume", help="resume session id")
    p.add_argument("--config", help="config file path")
    p.add_argument("--local", action="store_true",
                   help="force local-only, never call the LLM")
    p.add_argument("--force", action="store_true",
                   help="overwrite an existing export output")
    p.add_argument("--daemon", action="store_true",
                   help="run the prompt through aiad (shared session/"
                        "approval service; start: aia daemon start)")
    p.add_argument("--no-stream", action="store_true",
                   help="wait for the full reply instead of streaming")
    p.add_argument("--max-steps", type=int, default=None, metavar="N",
                   help="agent loop rounds: plan/execute/observe "
                        "(default 5)")
    return p


def _resolve_all(args: argparse.Namespace, cfg: Config,
                 session) -> list[Path]:
    patterns = list(args.targets)
    if args.list_file:
        patterns = [str(p) for p in resolve_list_file(
            args.list_file, args.group or None)] + patterns
    # Expand @set / @last references from the session.
    expanded: list[str] = []
    for pattern in patterns:
        if pattern.startswith("@"):
            expanded.extend(session.get_working_set(pattern))
        else:
            expanded.append(pattern)
    resolved = resolve_targets(expanded)
    blocked = [p for p in resolved if not cfg.is_allowed(p)]
    if blocked:
        raise PermissionError(
            f"targets outside allowed scope: {blocked} (see config [scope])")
    return resolved


def _doctor(cfg: Config, out: Output) -> int:
    checks = [("python", sys.version.split()[0]),
              ("ripgrep", shutil.which("rg") or "missing (Python fallback used)"),
              ("gio trash", shutil.which("gio") or "missing"),
              ("wl-copy (Wayland)", shutil.which("wl-copy") or "missing"),
              ("wl-paste (Wayland)", shutil.which("wl-paste") or "missing"),
              ("getent", shutil.which("getent") or "missing"),
              ("pandoc (pdf/odt/docx export)",
               shutil.which("pandoc") or "missing (md/txt/html still work)")]
    for name, value in checks:
        out.line(f"{name}: {value}")
    from .llm.base import BackendNotConfigured
    from .llm.stubs import load_backend
    try:
        models = load_backend(cfg.backend, cfg).list_models()
        out.ok(f"{cfg.endpoint_name}: {len(models)} model(s): "
               + ", ".join(m.name for m in models))
        if models and not any(
                m.name == cfg.model or m.name == f"{cfg.model}:latest"
                for m in models):
            out.warn(f"config model '{cfg.model}' is not on endpoint "
                     f"{cfg.endpoint_name!r}; pick one listed above "
                     "with --model")
    except (OllamaUnavailable, BackendNotConfigured, ValueError) as exc:
        out.warn(str(exc))
    out.line(f"config model: {cfg.model}  backend: {cfg.backend}")
    _endpoints(cfg, out)
    out.line(f"tools: {'enabled' if cfg.tools_enabled else 'disabled'}"
             f" approval={cfg.tools_approval}"
             f" mcp_servers={sorted(cfg.mcp_servers) or 'none'}")
    out.line(f"vaults found: {cfg.existing_vaults or 'none'}")
    clip = PlasmaClipboardPlugin().status(cfg)
    out.line(f"clipboard: session={clip['session']} "
             f"read={clip['read_backends'] or 'none'} "
             f"write={clip['write_backends'] or 'none'}")
    return 0


def _endpoints(cfg: Config, out: Output) -> int:
    """aia endpoints: every named endpoint, honest loopback/remote
    labels, standby marked, secrets never shown (env name only)."""
    import os

    from .lib.endpoint import endpoint_label
    for name in sorted(cfg.endpoints):
        ep = cfg.endpoint_for(name)
        assert ep is not None
        active = "*" if name == cfg.endpoint_name else " "
        key = ""
        if ep.api_key_env:
            present = "set" if os.environ.get(ep.api_key_env) else "unset"
            key = f"  key_env={ep.api_key_env}({present})"
        out.event("endpoint", name=name, type=ep.type,
                  base_url=ep.base_url, model=ep.model,
                  enabled=ep.enabled, active=name == cfg.endpoint_name,
                  label=endpoint_label(ep.base_url))
        out.line(
            f"{active} {name:<14} {ep.type:<7} {ep.base_url} "
            f"({endpoint_label(ep.base_url)}) model={ep.model or '-'} "
            f"{'enabled' if ep.enabled else 'standby'}{key}"
            + (f"  {ep.description}" if ep.description else ""))
    out.line("switch: --endpoint NAME | /endpoint NAME in shell | "
             "default_endpoint in [llm]; remote endpoints need "
             "network_llm = true under [permissions]")
    return 0


def _notes(cfg: Config, out: Output, session, argv: list[str]) -> int:
    if not argv:
        raise ValueError("usage: aia notes search|read|tags|backlinks|context ...")
    notes, action, rest = KnowledgeNotesPlugin(), argv[0], argv[1:]
    metrics = Metrics()
    if action == "search" and rest:
        hits = notes.search(cfg, " ".join(rest))
        for hit in hits:
            out.event("note_hit", **hit)
            out.line(f"{hit['path']}:{hit['line']}  {hit['title']}"
                     + (f"  {hit['snippet']}" if hit["snippet"] else ""))
        session.set_working_set("last", [h["path"] for h in hits])
        metrics.scanned, metrics.applied = len(hits), len(hits)
    elif action == "read" and rest:
        start = int(rest[1]) if len(rest) > 1 else 1
        for line in notes.read(cfg, rest[0], start=start):
            out.line(line)
        metrics.applied = 1
    elif action == "tags":
        for tag, count in notes.tags(cfg).items():
            out.line(f"#{tag}  {count}")
            metrics.applied += 1
    elif action == "backlinks" and rest:
        for hit in notes.backlinks(cfg, " ".join(rest)):
            out.line(f"{hit['path']}  {hit['title']}")
            metrics.applied += 1
    elif action == "context" and rest:
        out.line(notes.context(cfg, " ".join(rest)))
        metrics.applied = 1
    else:
        raise ValueError(f"unknown notes action: {action!r} "
                         "(search|read|tags|backlinks|context)")
    out.summary(metrics)
    return 0


def _clip(cfg: Config, out: Output, argv: list[str]) -> int:
    if not argv:
        raise ValueError("usage: aia clip get|set [text...]|status")
    clip, action, rest = PlasmaClipboardPlugin(), argv[0], argv[1:]
    if action == "get":
        text = clip.get_text(cfg)
        out.event("clipboard", text=text)
        if not out.json_mode:
            sys.stdout.write(text if text.endswith("\n") or not text
                             else text + "\n")
        return 0
    if action == "set":
        text = " ".join(rest)
        if not text and not sys.stdin.isatty():
            text = sys.stdin.read()
        if not text:
            raise ValueError("aia clip set needs text (argument or stdin)")
        out.ok(f"clipboard set via {clip.set_text(cfg, text)}")
        return 0
    if action == "status":
        status = clip.status(cfg)
        out.event("clipboard_status", **status)
        for key, value in status.items():
            out.line(f"{key}: {value}")
        return 0
    raise ValueError(f"unknown clip action: {action!r} (get|set|status)")


def _format_entry(entry: dict) -> str:
    return "  ".join(f"{k}={','.join(map(str, v)) if isinstance(v, list) else v}"
                     for k, v in entry.items())


def _getent(cfg: Config, out: Output, argv: list[str]) -> int:
    if not argv:
        raise ValueError("usage: aia getent passwd|group|hosts|services|"
                         "protocols|networks [key]")
    entries = GetentPlugin().lookup(cfg, argv[0], argv[1] if len(argv) > 1 else None)
    if not entries:
        out.warn(f"no {argv[0]} entry for {argv[1]!r}")
        return 1
    for entry in entries:
        out.event("getent_entry", database=argv[0], **entry)
        out.line(_format_entry(entry))
    return 0


def _whoami(cfg: Config, out: Output) -> int:
    entry = GetentPlugin().whoami(cfg)
    out.event("whoami", **entry)
    out.line(_format_entry(entry))
    return 0


def _export(cfg: Config, out: Output, argv: list[str], force: bool) -> int:
    if len(argv) != 2:
        raise ValueError("usage: aia export <input> <output.md|.txt|.html|"
                         ".pdf|.odt|.docx> [--force]")
    result = DocExporterPlugin().export(cfg, argv[0], argv[1], overwrite=force)
    out.event("export", **result)
    out.ok(f"exported {result['format']}: {result['output']} "
           f"({result['bytes']} bytes)")
    return 0


def _tools(cfg: Config, out: Output, mcp_only: bool = False) -> int:
    """aia tools / aia mcp: what the model can call, from where, gated how.
    MCP servers are started for discovery, then shut down."""
    from .agent import _private_context_allowed
    from .tools import build_registry
    registry = build_registry(cfg)
    try:
        specs = registry.specs(
            cfg, _private_context_allowed(cfg, cfg.backend))
        for error in registry.errors:
            out.warn(f"tool provider unavailable: {error}")
        shown = 0
        for spec in sorted(specs, key=lambda s: s.name):
            if mcp_only and not spec.provider.startswith("mcp_"):
                continue
            gate = "gate" if spec.needs_approval(cfg) else "auto"
            out.event("tool", name=spec.name, provider=spec.provider,
                      risk=spec.risk.value, approval=gate,
                      description=spec.description)
            out.line(f"{spec.name}  [{spec.risk.value}/{gate}]  "
                     f"{spec.description}")
            shown += 1
        if mcp_only and not cfg.mcp_servers:
            out.line("no MCP servers configured; add [mcp.servers.<name>] "
                     "to config.toml (see docs/mcp-servers.md)")
        out.line(f"{shown} tool(s)")
        return 0
    finally:
        registry.close()


def _shell(cfg: Config, out: Output, session, store: SessionStore) -> int:
    """aia shell (default with no prompt): / commands + @file menu."""
    from .shell import Shell
    handlers = {
        "notes": lambda argv: _notes(cfg, out, session, argv),
        "clip": lambda argv: _clip(cfg, out, argv),
        "getent": lambda argv: _getent(cfg, out, argv),
        "whoami": lambda argv: _whoami(cfg, out),
        "export": lambda argv: _export(
            cfg, out, [a for a in argv if a != "--force"],
            "--force" in argv),
        "doctor": lambda argv: _doctor(cfg, out),
        "endpoints": lambda argv: _endpoints(cfg, out),
        "tools": lambda argv: _tools(cfg, out),
        "mcp": lambda argv: _tools(cfg, out, mcp_only=True),
    }
    return Shell(cfg, out, session, store, handlers=handlers).run()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.version:
        print(f"aia {__version__}")
        return 0
    if args.gui:
        print(f"aia --gui: {NOT_BUILT}", file=sys.stderr)
        return 2
    cfg: Config = load_config(args.config)
    if args.verbose:
        cfg.verbose = True
    if args.auto_approve:
        cfg.auto_approve = True
    if args.think is not None:
        try:
            cfg.think = parse_bool(args.think)
        except ValueError as exc:
            print(f"aia --think: {exc}", file=sys.stderr)
            return 2
    endpoint_choice = args.endpoint or args.backend
    if endpoint_choice:
        try:
            cfg.select_endpoint(endpoint_choice)
        except ValueError:
            cfg.backend = endpoint_choice  # legacy stub name
    if args.model:
        cfg.model = args.model
    if args.max_steps:
        cfg.max_steps = max(1, args.max_steps)
    if args.no_stream:
        cfg.stream = False
    out = Output(verbose=cfg.verbose, json_mode=args.json)
    out.verbose_line(f"think={str(cfg.think).lower()} "
                     f"auto_approve={str(cfg.auto_approve).lower()}")
    store = SessionStore()
    session = store.load_or_create(args.resume)
    out.verbose_line(f"session: {session.id} (resume with --resume {session.id})")
    # Piped stdin is NOT read here. It is read lazily by the agent, only
    # on the LLM path (where it is task context). Reading it eagerly would
    # consume approval answers (y/n) piped to the approval gate, and a
    # bare `sys.stdin.read()` would hang in a non-tty session with no EOF.
    try:
        if args.prompt == "daemon":
            from .daemon.cli import daemon_command
            return daemon_command(args.targets[0] if args.targets
                                  else "status")
        if args.prompt in ("doctor",) and not args.targets:
            return _doctor(cfg, out)
        if args.prompt == "endpoints" and not args.targets:
            return _endpoints(cfg, out)
        if args.prompt == "notes":
            code = _notes(cfg, out, session, args.targets)
            store.save(session)
            return code
        if args.prompt == "clip":
            return _clip(cfg, out, args.targets)
        if args.prompt == "getent":
            return _getent(cfg, out, args.targets)
        if args.prompt == "whoami" and not args.targets:
            return _whoami(cfg, out)
        if args.prompt == "export":
            return _export(cfg, out, args.targets, args.force)
        if args.prompt in ("tools", "mcp") and not args.targets:
            return _tools(cfg, out, mcp_only=args.prompt == "mcp")
        if args.prompt in ("list", "search") and args.targets:
            # Direct local subcommand form: aia search PATTERN targets...
            # --list-file / --group still apply to the target list.
            import copy as _copy
            sub_args = _copy.copy(args)
            pattern = args.targets[0] if args.prompt == "search" else ""
            sub_args.targets = args.targets[1:] if args.prompt == "search" else args.targets
            resolved = _resolve_all(sub_args, cfg, session) or [Path.cwd()]
            fs = FilesystemPlugin()
            metrics = Metrics()
            if args.prompt == "search":
                hits = fs.search(cfg, pattern, resolved)
                for hit in hits:
                    out.line(f"{hit['path']}:{hit['line']}: {hit['text']}")
                session.set_working_set("last", sorted({h["path"] for h in hits}))
                metrics.applied = len(hits)
            else:
                for target in resolved:
                    out.line(str(target))
                metrics.applied = len(resolved)
            metrics.scanned = len(resolved)
            out.summary(metrics)
            store.save(session)
            return 0
        if not args.prompt or args.prompt == "shell":
            return _shell(cfg, out, session, store)
        prompt = args.prompt
        targets = _resolve_all(args, cfg, session)
        if args.daemon:
            from .daemon.client import DaemonClient, DaemonUnavailable
            try:
                return DaemonClient().prompt(
                    prompt, targets, session_id=session.id, out=out,
                    flags={"auto_approve": cfg.auto_approve,
                           "dry_run": args.dry_run, "think": cfg.think,
                           "stream": cfg.stream,
                           "max_steps": cfg.max_steps,
                           "verbose": cfg.verbose})
            except DaemonUnavailable as exc:
                out.error(str(exc))
                return 1
        if args.local:
            planned = plan(prompt, targets, cfg)
            code = run_plan(planned, cfg, out, dry_run=args.dry_run)
            store.save(session)
            return code
        metrics = run_prompt(prompt, targets, cfg, out, session,
                             dry_run=args.dry_run,
                             backend_override=args.endpoint or args.backend,
                             model_override=args.model)
        store.save(session)
        return 3 if metrics.failed else 0
    except (PermissionError, ValueError, FileNotFoundError,
            FileExistsError) as exc:
        out.error(str(exc))
        return 2
    except (OllamaUnavailable, ModelNotFoundError, ClipboardUnavailable,
            RuntimeError) as exc:
        out.error(str(exc))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
