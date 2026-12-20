"""The tool-calling agent loop: model proposes, aia gates + executes.

One round: send messages + tool schemas to ``backend.chat_with_tools``;
for each proposed call, resolve it in the registry, show the approval
card (mutating tools gate exactly like shell plans; read-only tools
run unless config says otherwise), execute locally, and feed the
result back as a ``tool`` message. Ends when the model replies with
plain content, a call is refused, or ``cfg.max_steps`` rounds run.

Returns ``None`` when tool calling is unavailable (backend/model does
not support it, no tools registered) so the caller falls back to the
JSON-plan loop -- graceful degradation, never a dead prompt.

Safety invariants, same as the plan path:
- unknown/hallucinated tool names are reported to the model, never run
- destructive tools need a destructive verb in the prompt (intent guard)
- dry-run shows cards and executes nothing
- --auto-approve still shows the card; permissions/scope still apply
  inside each provider
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Config
from ..executor import _approval_input_available, approval_gate
from ..llm.base import LLMMessage, ToolsUnsupportedError
from ..output import Output
from ..planner import DESTRUCTIVE, DESTRUCTIVE_VERBS, Plan
from ..plugins.base import RiskLevel
from ..tools.provider import ToolRegistry, ToolSpec

TOOL_SYSTEM_PROMPT = (
    "You are aia, a local workstation assistant with tools. Use the "
    "tools to do the task; do not describe commands for the user to "
    "run. Touch only the given targets. Never delete, rename, or "
    "overwrite anything unless the task explicitly asks. When the "
    "task is complete, reply with a short plain-text summary of what "
    "was done. If a tool fails, read the error and either correct "
    "the call or explain plainly why it cannot be done.")

_MAX_RESULT_CHARS = 6000


@dataclass
class ToolLoopResult:
    applied: int = 0
    planned: int = 0
    failed: int = 0
    skipped: int = 0
    summary: str = ""


def _parse_call(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Ollama tool_call shape -> (qualified name, args dict).
    Tolerates arguments as a JSON string (some templates emit that)."""
    function = raw.get("function") or {}
    name = str(function.get("name") or raw.get("name") or "")
    args = function.get("arguments", raw.get("arguments", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return name, args if isinstance(args, dict) else {}


def _result_text(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(
        value, default=str, indent=1)
    return text[:_MAX_RESULT_CHARS]


def _gate(spec: ToolSpec, args: dict[str, Any], cfg: Config,
          out: Output, input_fn, dry_run: bool) -> str:
    """Approval decision for one call: 'y' run, 'n' refuse, 's' skip.
    Reuses the plan approval card/gate so every frontend (CLI, shell,
    daemon approval queue) renders tool calls identically."""
    plan = Plan(kind="tool",
                command=f"{spec.name}({json.dumps(args, default=str)})",
                summary=f"Tool call: {spec.name} [{spec.risk.value}]",
                destructive=spec.risk is RiskLevel.DESTRUCTIVE,
                requires_approval=True)
    if dry_run:
        out.approval_card(plan, Path.cwd())
        out.line("dry-run: tool not executed")
        return "s"
    if not spec.needs_approval(cfg) or not cfg.require_approval:
        out.verbose_line(f"tool {spec.name}: read-only/config-approved, "
                         "running without gate")
        return "y"
    if cfg.auto_approve:
        out.approval_card(plan, Path.cwd())
        out.warn("auto-approved (--auto-approve)")
        out.event("auto_approved", command=plan.command)
        return "y"
    if not _approval_input_available(input_fn):
        out.error("approval required but no terminal or piped input; "
                  "run interactively, pipe y/n, use --auto-approve, "
                  "or use --dry-run")
        return "n"
    return approval_gate(plan, cfg, out, input_fn)


def run_tool_loop(prompt: str, targets: list[Path], cfg: Config,
                  out: Output, backend: Any, model: str,
                  registry: ToolRegistry, *, context: str = "",
                  allow_private: bool | None = None,
                  dry_run: bool = False, input_fn=None
                  ) -> ToolLoopResult | None:
    """Run the loop, or None to fall back to JSON plans."""
    if not cfg.tools_enabled or not getattr(backend, "supports_tools", False):
        return None
    tools = registry.ollama_tools(cfg, allow_private)
    for error in registry.errors:
        out.warn(f"tool provider unavailable: {error}")
    if not tools:
        return None
    messages = [
        LLMMessage(role="system", content=TOOL_SYSTEM_PROMPT),
        LLMMessage(role="user", content=(
            f"Targets: {targets}{context}\nTask: {prompt}")),
    ]
    result = ToolLoopResult()
    for _round in range(1, cfg.max_steps + 1):
        try:
            reply = backend.chat_with_tools(
                messages, tools, model=model, think=cfg.think)
        except ToolsUnsupportedError as exc:
            out.verbose_line(f"{exc}")
            return None if result.planned == 0 else result
        if not reply.tool_calls:
            result.summary = reply.content.strip()
            if result.summary:
                out.line(result.summary)
            return result
        messages.append(LLMMessage(
            role="assistant", content=reply.content,
            tool_calls=reply.tool_calls))
        for raw in reply.tool_calls:
            name, args = _parse_call(raw)
            result.planned += 1
            spec = registry.get(cfg, name, allow_private)
            if spec is None:
                messages.append(LLMMessage(
                    role="tool", tool_name=name,
                    content=f"error: unknown tool {name!r}; "
                            "use only the tools offered"))
                result.failed += 1
                continue
            destructive = spec.risk is RiskLevel.DESTRUCTIVE or bool(
                spec.destructive_arg
                and DESTRUCTIVE.search(str(args.get(spec.destructive_arg, ""))))
            if destructive and not DESTRUCTIVE_VERBS.search(prompt):
                messages.append(LLMMessage(
                    role="tool", tool_name=name,
                    content="error: destructive tool refused; the task "
                            "never asked for deletion/renaming/overwrite"))
                result.failed += 1
                continue
            decision = _gate(spec, args, cfg, out, input_fn, dry_run)
            if decision != "y":
                result.skipped += 1
                messages.append(LLMMessage(
                    role="tool", tool_name=name,
                    content="error: user did not approve this tool call"))
                if decision == "n":
                    return result
                continue
            out.verbose_line(f"tool call: {name}({args})")
            out.event("tool_call", tool=name, args=args)
            try:
                value = registry.call(cfg, spec, args)
            except Exception as exc:  # noqa: BLE001 -- fed back to model
                result.failed += 1
                messages.append(LLMMessage(
                    role="tool", tool_name=name,
                    content=f"error: {type(exc).__name__}: {exc}"))
                continue
            result.applied += 1
            text = _result_text(value)
            out.event("tool_result", tool=name, text=text[:500])
            messages.append(LLMMessage(role="tool", tool_name=name,
                                       content=text))
    out.warn(f"stopped at max_steps={cfg.max_steps}; "
             "raise with --max-steps or /steps")
    return result
