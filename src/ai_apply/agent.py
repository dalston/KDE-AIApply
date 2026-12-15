"""Agentic loop, CLI edition (no daemon yet).

Flow: resolve targets -> router picks backend -> planner proposes a plan
(one-liner or temp script) -> executor gates and runs it. Local-only
tasks (list / find / search / count) run without the LLM, so they work
when Ollama is not running. Read-only prompts (summarize / explain /
what / how ...) are answered in prose from note/file context and never
become executable plans. Everything else asks the routed backend for
a JSON plan, validated by ``planner.plan_from_llm`` and
``planner.validate_intent``; a malformed, non-executable, or
intent-mismatched reply is reported, never executed. Notes context
from the knowledge_notes plugin is offered only to the local backend --
vault contents never leave the workstation for a remote model.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from .config import Config
from .executor import run_plan
from .llm.base import ModelNotFoundError, OllamaUnavailable
from .llm.stubs import load_backend
from .output import Metrics, Output
from .planner import MULTI_STEP, READ_ONLY, plan, plan_from_llm, validate_intent
from .plugins.filesystem import FilesystemPlugin
from .plugins.knowledge_notes import KnowledgeNotesPlugin
from .router import route, route_local_only
from .session_store import Session

SYSTEM_PROMPT = (
    "You are aia, a local workstation assistant. Reply with JSON only, "
    "no prose, no markdown fences. Either a one-liner:\n"
    '{"kind": "oneliner", "command": "<single shell command>", '
    '"summary": "<one line>"}\n'
    "or, for multi-step work (loops, bulk renames, batch transforms), "
    "a complete script:\n"
    '{"kind": "script", "script_kind": "bash"|"python", '
    '"source": "<full script source>", "summary": "<one line>"}\n'
    "Rules: touch only the given targets; quote every path; never "
    "propose rm -rf (use `gio trash` for deletions); never delete, "
    "rename, or overwrite anything unless the task explicitly asks; "
    "scripts must be idempotent, fail loudly, and print a short "
    "summary of what changed.")


def _notes_context(prompt: str, cfg: Config, backend_name: str,
                   out: Output) -> str:
    """Budgeted vault excerpts for the local model only; '' otherwise."""
    if backend_name != "ollama_local" or not cfg.has_permission("notes_read"):
        return ""
    try:
        block = KnowledgeNotesPlugin().context(cfg, prompt, max_chars=2000)
    except (PermissionError, ValueError, OSError):
        return ""
    if block:
        out.verbose_line("notes context: vault excerpts included (local only)")
        return f"\n--- notes context (cite filenames) ---\n{block}\n"
    return ""


_TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text", ".org", ".rst"}
_STOPWORDS = {"summarize", "summarise", "summary", "explain", "describe",
              "review", "analyse", "analyze", "compare", "what", "why",
              "how", "who", "when", "where", "which", "tell", "give",
              "outline", "overview", "notes", "note", "my", "the", "a",
              "an", "on", "about", "of", "in", "me", "please"}


def _keywords(prompt: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9_-]+", prompt.lower())
            if w not in _STOPWORDS and len(w) > 2]


def _answer_context(prompt: str, targets: list[Path], cfg: Config,
                    backend_name: str, out: Output,
                    max_chars: int = 6000) -> str:
    """Excerpts for an answer: explicit files, keyword-matched files
    under target dirs, and (local backend only) vault notes."""
    blocks: list[str] = []
    used = 0

    def add(name: str, text: str) -> None:
        nonlocal used
        block = f"[{name}]\n{text.strip()}"
        if used + len(block) > max_chars:
            block = block[:max(max_chars - used, 0)]
        if block.strip():
            blocks.append(block)
            used += len(block) + 2

    keywords = _keywords(prompt)
    for target in targets:
        if used >= max_chars:
            break
        if target.is_file() and target.suffix.lower() in _TEXT_SUFFIXES:
            try:
                add(target.name, target.read_text(
                    encoding="utf-8", errors="replace")[:3000])
            except OSError:
                continue
        elif target.is_dir():
            scored = []
            for path in target.rglob("*"):
                if not path.is_file() or path.suffix.lower() not in _TEXT_SUFFIXES:
                    continue
                if any(part.startswith(".") for part in path.parts):
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                score = sum(3 for k in keywords if k in path.name.lower())
                score += sum(min(text.lower().count(k), 5) for k in keywords)
                if score or not keywords:
                    scored.append((score, path, text))
            for _score, path, text in sorted(
                    scored, key=lambda item: -item[0])[:5]:
                if used >= max_chars:
                    break
                add(path.name, text[:2000])
    notes = _notes_context(prompt, cfg, backend_name, out)
    if notes and used < max_chars:
        add("notes", notes[:max_chars - used])
    return "\n\n".join(blocks)


def _answer(prompt: str, targets: list[Path], cfg: Config, out: Output,
            route_info, backend: Any | None, metrics: Metrics) -> Metrics:
    """Read-only prompt: answer in prose from context, execute nothing."""
    context = _answer_context(prompt, targets, cfg, route_info.backend, out)
    wants_notes = bool(re.search(r"\b(notes?|vault)\b", prompt, re.IGNORECASE))
    if wants_notes and not context:
        out.error("no matching notes found for that request; "
                  "nothing summarized")
        metrics.failed += 1
        out.summary(metrics)
        return metrics
    backend = backend or load_backend(route_info.backend, cfg)
    try:
        reply = backend.generate(
            "You are aia, a local workstation assistant. Answer the "
            "request directly and concisely. Use only the context "
            "below when it is provided, cite filenames like [name.md], "
            "and say plainly if the context does not cover something. "
            "Do not propose commands.\n"
            f"\n--- context ---\n{context or '(none)'}\n"
            f"\nRequest: {prompt}",
            model=route_info.model, think=cfg.think)
    except (OllamaUnavailable, ModelNotFoundError) as exc:
        out.error(str(exc))
        metrics.failed += 1
        out.summary(metrics)
        return metrics
    out.event("answer", text=reply.strip())
    out.line(reply.strip())
    metrics.applied = 1
    out.summary(metrics)
    return metrics


def _ask_llm(prompt: str, targets: list[Path], cfg: Config, out: Output,
             route_info, backend: Any | None):
    """One LLM round-trip -> validated Plan. Raises on any failure."""
    # Piped stdin is task context, read only now (non-blocking) so it is
    # not consumed before an approval gate that needs the same stdin.
    if not sys.stdin.isatty():
        try:
            import select
            if select.select([sys.stdin], [], [], 0.0)[0]:
                if stdin_text := sys.stdin.read():
                    prompt = f"{prompt}\n--- stdin ---\n{stdin_text}"
        except (OSError, ValueError):
            pass
    hint = ("This is multi-step work: reply with a script plan."
            if MULTI_STEP.search(prompt) else
            "Prefer a one-liner; use a script only if truly multi-step.")
    backend = backend or load_backend(route_info.backend, cfg)
    reply = backend.generate(
        f"{SYSTEM_PROMPT}\n{hint}\nTargets: {targets}"
        f"{_notes_context(prompt, cfg, route_info.backend, out)}"
        f"\nTask: {prompt}",
        model=route_info.model, think=cfg.think)
    data = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
    return validate_intent(prompt, plan_from_llm(data, targets))


def run_prompt(prompt: str, targets: list[Path], cfg: Config, out: Output,
               session: Session, dry_run: bool = False,
               backend_override: str | None = None,
               model_override: str | None = None,
               input_fn=None, backend: Any | None = None) -> Metrics:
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
                     f" think={str(cfg.think).lower()}"
                     f" auto_approve={str(cfg.auto_approve).lower()}"
                     f" ({route_info.reason})")
    out.event("plan", backend=route_info.backend, model=route_info.model,
              think=cfg.think, auto_approve=cfg.auto_approve)
    if READ_ONLY.search(prompt):
        out.verbose_line("read-only request: answering from context, "
                         "no plan will be executed")
        return _answer(prompt, targets, cfg, out, route_info, backend,
                       metrics)
    planned = plan(prompt, targets, cfg)
    metrics.planned += 1
    if planned.kind == "tool" and planned.command == prompt.strip():
        try:
            planned = _ask_llm(prompt, targets, cfg, out, route_info, backend)
        except (OllamaUnavailable, ModelNotFoundError) as exc:
            out.error(str(exc))
            metrics.failed += 1
            out.summary(metrics)
            return metrics
        except (ValueError, KeyError, IndexError) as exc:
            out.error(f"LLM reply was not a valid plan ({exc}); "
                      "nothing executed")
            metrics.failed += 1
            out.summary(metrics)
            return metrics
        except Exception as exc:  # stub backend etc.
            out.warn(f"backend {route_info.backend} unavailable ({exc})")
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
