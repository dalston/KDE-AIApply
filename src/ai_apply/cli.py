"""Primary CLI (`aia`).

Usage:
    aia "list *.md" [targets...]
    aia "search TODO" --list-file targets.txt --group logs
    cat build.log | aia "extract failing targets"
    aia --resume <id> "delete the .bak ones from @last"
    aia search <pattern> [targets...]      # local, no LLM needed
    aia list [targets...]                  # local, no LLM needed
    aia doctor                             # environment checks
    aia --gui                              # planned Slice 4, not built yet

Flags: --verbose/-v, --json, --dry-run, --model, --backend, --group,
--list-file, --resume, --config. Approval gate applies to every mutation.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import __version__
from .agent import run_prompt
from .config import Config, load_config
from .executor import run_plan
from .llm.base import ModelNotFoundError, OllamaUnavailable
from .llm.ollama_local import OllamaLocalBackend
from .output import Metrics, Output
from .planner import plan
from .plugins.filesystem import FilesystemPlugin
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
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--model", help="override default Ollama model")
    p.add_argument("--backend", help="override LLM backend")
    p.add_argument("--group", action="append", default=[],
                   help="INI group from --list-file (repeatable)")
    p.add_argument("--list-file", help="file with one target/pattern per line")
    p.add_argument("--resume", help="resume session id")
    p.add_argument("--config", help="config file path")
    p.add_argument("--local", action="store_true",
                   help="force local-only, never call the LLM")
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
              ("wl-paste (Wayland)", shutil.which("wl-paste") or "missing")]
    for name, value in checks:
        out.line(f"{name}: {value}")
    try:
        models = OllamaLocalBackend(cfg).list_models()
        out.ok(f"ollama: {len(models)} model(s): "
               + ", ".join(m.name for m in models))
        if not any(m.name == cfg.model or m.name == f"{cfg.model}:latest"
                   for m in models):
            out.warn(f"config model '{cfg.model}' is not pulled; "
                     f"run `ollama pull {cfg.model}` or pick one listed above")
    except OllamaUnavailable as exc:
        out.warn(str(exc))
    out.line(f"config model: {cfg.model}  backend: {cfg.backend}")
    out.line(f"vaults found: {cfg.existing_vaults or 'none'}")
    return 0


def _repl(cfg: Config, out: Output, session, store: SessionStore) -> int:
    out.info("aia repl: type a prompt, Ctrl-D / 'exit' to quit")
    while True:
        try:
            prompt = input("aia> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if prompt in ("exit", "quit"):
            break
        if prompt:
            run_prompt(prompt, [], cfg, out, session)
            store.save(session)
    return 0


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
    out = Output(verbose=cfg.verbose, json_mode=args.json)
    store = SessionStore()
    session = store.load_or_create(args.resume)
    out.verbose_line(f"session: {session.id} (resume with --resume {session.id})")
    # Piped stdin is NOT read here. It is read lazily by the agent, only
    # on the LLM path (where it is task context). Reading it eagerly would
    # consume approval answers (y/n) piped to the approval gate, and a
    # bare `sys.stdin.read()` would hang in a non-tty session with no EOF.
    try:
        if args.prompt in ("doctor",) and not args.targets:
            return _doctor(cfg, out)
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
        if not args.prompt:
            return _repl(cfg, out, session, store)
        prompt = args.prompt
        targets = _resolve_all(args, cfg, session)
        if args.local:
            planned = plan(prompt, targets, cfg)
            code = run_plan(planned, cfg, out, dry_run=args.dry_run)
            store.save(session)
            return code
        metrics = run_prompt(prompt, targets, cfg, out, session,
                             dry_run=args.dry_run,
                             backend_override=args.backend,
                             model_override=args.model)
        store.save(session)
        return 3 if metrics.failed else 0
    except (PermissionError, ValueError, FileNotFoundError) as exc:
        out.error(str(exc))
        return 2
    except (OllamaUnavailable, ModelNotFoundError) as exc:
        out.error(str(exc))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
