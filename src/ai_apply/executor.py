"""Executor: approval gate + sandboxed execution + cleanup.

Nothing mutating runs without explicit approval (y/n/e/s). The gate shows
the exact command or script source, cwd, resolved targets and a plain
impact summary, flagging destructive ops (rm, overwrite, chmod/chown,
recursive). Temp scripts are removed after success, kept on failure or
with --verbose. Subprocesses have a configurable timeout.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .config import Config
from .output import Output
from .planner import Plan

InputFn = Callable[[str], str]


def _approval_input_available(input_fn: InputFn | None) -> bool:
    """True if the gate can read an answer: a tty, piped data, or a test fn."""
    if input_fn is not None:
        return True
    if sys.stdin.isatty():
        return True
    try:
        import select
        return bool(select.select([sys.stdin], [], [], 0.0)[0])
    except (OSError, ValueError):
        return False


def _editor() -> str:
    return os.environ.get("EDITOR", "vi")


def approval_gate(plan: Plan, cfg: Config, out: Output,
                  input_fn: InputFn | None = None,
                  cwd: Path | None = None) -> str:
    """Return 'y' | 'n' | 's' (skip). 'e' edits then re-prompts.
    Non-interactive (no tty / --json) defaults to 'n' unless dry-run."""
    ask = input_fn or input
    out.approval_card(plan, cwd or Path.cwd())
    while True:
        try:
            choice = ask("[y] approve  [n] cancel  [e] edit  [s] skip: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "n"
        if choice in ("y", "n", "s"):
            return choice
        if choice == "e":
            editor = _editor()
            target = plan.script_path or Path("/tmp/aia_command.txt")
            if plan.script_path is None:
                target.write_text(plan.command, encoding="utf-8")
            subprocess.run([editor, str(target)])
            if plan.script_path is None:
                plan.command = target.read_text(encoding="utf-8").strip()
            # Script edits live in the file; command stays the path.
            plan.refresh_destructive()
            out.approval_card(plan, cwd or Path.cwd())
            continue
        out.line("answer y, n, e or s")


def run_plan(plan: Plan, cfg: Config, out: Output,
             input_fn: InputFn | None = None,
             dry_run: bool = False) -> int:
    """Execute an approved plan. Returns a process-style exit code."""
    if plan.kind == "none":
        return 0
    if plan.kind not in ("oneliner", "script"):
        out.error(f"plan kind {plan.kind!r} needs the LLM planner; "
                  "drop --local so the agent can ask the model")
        return 2
    permission = {"oneliner": "exec_oneliner", "script": "exec_script"}.get(
        plan.kind)
    if permission and not cfg.has_permission(permission):
        out.error(f"permission {permission!r} is disabled in config "
                  "[permissions]; nothing executed")
        _cleanup(plan, cfg, out, failed=False)
        return 2
    if plan.requires_approval and cfg.require_approval and not dry_run:
        if cfg.auto_approve:
            # --auto-approve: gate skipped, card still shown for the
            # record; permissions/scope above still apply, and
            # --dry-run (checked below) still executes nothing.
            out.approval_card(plan, Path.cwd())
            out.warn("auto-approved (--auto-approve)")
            out.event("auto_approved", command=plan.command)
            plan.decision = "y"
        elif not _approval_input_available(input_fn):
            out.error("approval required but no terminal or piped input; "
                      "run interactively, pipe y/n, use --auto-approve, "
                      "or use --dry-run")
            return 2
        else:
            decision = approval_gate(plan, cfg, out, input_fn)
            plan.decision = decision
            if decision == "n":
                out.line("cancelled")
                _cleanup(plan, cfg, out, failed=False)
                return 130
            if decision == "s":
                out.line("skipped")
                _cleanup(plan, cfg, out, failed=False)
                return 0
    if dry_run:
        # Show exactly what would run -- reviewing the script is the point.
        out.approval_card(plan, Path.cwd())
        out.line("dry-run: nothing executed")
        _cleanup(plan, cfg, out, failed=False)
        return 0
    out.verbose_line(f"executing {plan.kind}: {plan.command}")
    if plan.kind == "oneliner":
        code, plan.output = _run_shell(plan.command, cfg, out)
        return code
    if plan.kind == "script" and plan.script_path:
        code, plan.output = _run_shell(str(plan.script_path), cfg, out)
        _cleanup(plan, cfg, out, failed=code != 0)
        return code
    out.error(f"plan kind {plan.kind!r} needs the LLM planner; "
              "drop --local so the agent can ask the model")
    return 2


def _run_shell(command: str, cfg: Config, out: Output) -> tuple[int, str]:
    """Run, echo output live, and return (exit code, captured output)
    so the agent loop can feed the observation back to the model."""
    try:
        proc = subprocess.run(["bash", "-c", command],
                              timeout=cfg.timeout_seconds,
                              capture_output=True, text=True)
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return proc.returncode, (proc.stdout + proc.stderr)[-4000:]
    except subprocess.TimeoutExpired as exc:
        out.error(f"command timed out after {cfg.timeout_seconds}s")
        partial = (exc.stdout or b"") + (exc.stderr or b"")
        return 124, partial.decode("utf-8", "replace")[-4000:]
    except OSError as exc:
        out.error(f"failed to run command: {exc}")
        return 1, str(exc)


def _cleanup(plan: Plan, cfg: Config, out: Output, failed: bool) -> None:
    if not plan.script_path:
        return
    if failed or cfg.verbose:
        out.line(f"kept temp script: {plan.script_path}")
        return
    shutil.rmtree(plan.script_path.parent, ignore_errors=True)
