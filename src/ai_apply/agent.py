"""Agentic loop, CLI edition (Slice 2, no daemon).

Flow: resolve targets -> router picks backend -> planner proposes a plan
(tool / one-liner / script) -> executor gates and runs it. Local-only
tasks (list / find / search / count) run without the LLM, so they work
when Ollama is not running. LLM tasks ask ollama_local for a short plan;
a malformed LLM reply is reported, never executed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .config import Config
from .executor import run_plan
from .llm.base import ModelNotFoundError, OllamaUnavailable
from .llm.stubs import load_backend
from .output import Metrics, Output
from .planner import plan
from .plugins.filesystem import FilesystemPlugin
from .router import route, route_local_only
from .session_store import Session

SYSTEM_PROMPT = (
    "You are aia, a local workstation assistant. Reply with JSON only: "
    '{"kind": "oneliner"|"script"|"tool", "command": "...", '
    '"summary": "one line"}. Never include prose outside the JSON. '
    "Never propose rm -rf, or paths outside the given targets.")


def run_prompt(prompt: str, targets: list[Path], cfg: Config, out: Output,
               session: Session, dry_run: bool = False,
               backend_override: str | None = None,
               model_override: str | None = None,
               input_fn=None) -> Metrics:
    metrics = Metrics()
    metrics.scanned = len(targets)
    fs = FilesystemPlugin()
    # Local-only fast path: no LLM round-trip.
    if route_local_only(prompt):
        metrics.planned += 1
        if prompt.lower().startswith(("find", "search")):
            first_line = prompt.splitlines()[0] if prompt.splitlines() else prompt
            pattern = first_line.split(None, 1)[1] if len(first_line.split(None, 1)) > 1 else ""
            hits = fs.search(cfg, pattern, targets or [Path.cwd()])
            for hit in hits:
                out.line(f"{hit['path']}:{hit['line']}: {hit['text']}")
            session.set_working_set("last", sorted({h["path"] for h in hits}))
            metrics.applied = len(hits)
        elif prompt.lower().startswith("count"):
            count = sum(1 for t in (targets or [Path.cwd()])
                        for _ in (t.rglob("*") if t.is_dir() else [t])
                        if Path(_).is_file())
            out.line(str(count))
            metrics.applied = 1
        else:  # list / show
            for target in targets or [Path.cwd()]:
                out.line(str(target))
            metrics.applied = len(targets)
        out.summary(metrics)
        return metrics
    # LLM path.
    route_info = route(prompt, cfg, backend_override, model_override)
    out.verbose_line(f"backend: {route_info.backend} model: {route_info.model}"
                     f" ({route_info.reason})")
    out.event("plan", backend=route_info.backend, model=route_info.model)
    planned = plan(prompt, targets, cfg)
    metrics.planned += 1
    if planned.kind == "tool" and planned.command == prompt:
        # No local plan matched: ask the LLM for a JSON plan. Piped stdin
        # is task context here, read only now (non-blocking) so it is not
        # consumed before an approval gate that needs the same stdin.
        if not sys.stdin.isatty():
            try:
                import select
                if select.select([sys.stdin], [], [], 0.0)[0]:
                    if stdin_text := sys.stdin.read():
                        prompt = f"{prompt}\n--- stdin ---\n{stdin_text}"
            except (OSError, ValueError):
                pass
        try:
            backend = load_backend(route_info.backend, cfg)
            reply = backend.generate(
                f"{SYSTEM_PROMPT}\nTargets: {targets}\nTask: {prompt}",
                model=route_info.model)
            data = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
            planned = plan(data.get("command", prompt), targets, cfg)
            planned.summary = data.get("summary", planned.summary)
            if data.get("kind") == "oneliner":
                planned.kind, planned.command = "oneliner", data["command"]
        except (OllamaUnavailable, ModelNotFoundError) as exc:
            out.error(str(exc))
            metrics.failed += 1
            out.summary(metrics)
            return metrics
        except (ValueError, KeyError, IndexError):
            out.error("LLM reply was not valid plan JSON; nothing executed")
            metrics.failed += 1
            out.summary(metrics)
            return metrics
        except Exception as exc:  # stub backend etc: fall back to local
            out.warn(f"backend {route_info.backend} unavailable ({exc}); "
                     "falling back to ollama_local")
            metrics.failed += 1
            out.summary(metrics)
            return metrics
    code = run_plan(planned, cfg, out, input_fn=input_fn, dry_run=dry_run)
    if planned.decision in ("n", "s"):
        metrics.skipped = 1
    else:
        metrics.applied = 1 if code == 0 else 0
        metrics.failed = 0 if code == 0 else 1
        metrics.skipped = 1 if code == 130 else 0
    session.turns.append({"prompt": prompt, "code": code})
    out.summary(metrics)
    return metrics
