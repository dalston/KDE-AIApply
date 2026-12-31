"""Agentic loop, CLI edition (no daemon yet).

Flow: resolve targets -> router picks backend -> planner proposes a plan
(one-liner or temp script) -> executor gates and runs it. Local-only
tasks (list / find / search / count) run without the LLM, so they work
when Ollama is not running. Read-only prompts (summarize / explain /
what / how ...) are answered in prose from note/file context and never
become executable plans. Everything else asks the routed backend for
a JSON plan, validated by ``planner.plan_from_llm`` and
``planner.validate_intent``; a malformed, non-executable, or
intent-mismatched reply is reported, never executed. Automatic notes
context is offered only when the model endpoint is loopback
(lib/endpoint.py) -- vault contents never leave the workstation for a
remote model, whatever the backend is named.

Tool calling: when the backend supports it, the agent loop first runs
lib/tool_loop.py -- the model proposes tool calls (built-in plugins +
MCP servers, one registry), aia gates and executes them locally. A
backend/model without tool support falls back to the JSON-plan loop.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from .config import Config
from .executor import run_plan
from .lib.conversation import record_turn, render_context
from .lib.endpoint import endpoint_label, is_loopback_url
from .lib.streaming import stream_or_generate
from .lib.tool_loop import run_tool_loop
from .llm.base import ModelNotFoundError, OllamaUnavailable
from .llm.stubs import load_backend
from .output import Metrics, Output
from .planner import MULTI_STEP, READ_ONLY, WRITE_FILE, Plan, plan, plan_from_llm, validate_intent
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
    "Multi-step tasks: do one step per reply and add "
    '"more_steps": true when you need to see the result before '
    "deciding the next step; you will be shown the exit code and "
    'output. Reply {"kind": "done", "summary": "<what was accomplished>"} '
    "when the task is complete. If a step failed, reply with a "
    "corrected plan or done with an explanation.\n"
    "Rules: touch only the given targets; quote every path; never "
    "propose rm -rf (use `gio trash` for deletions); never delete, "
    "rename, or overwrite anything unless the task explicitly asks; "
    "scripts must be idempotent, fail loudly, and print a short "
    "summary of what changed.")


def _private_context_allowed(cfg: Config, backend_name: str) -> bool:
    """Automatic private context (vault excerpts) may go only to the
    Ollama-type endpoint *and* only when its URL is actually
    loopback. ``local`` pointed at a Tailscale/LAN host is remote;
    z2/custom/OpenAI-type endpoints never qualify, whatever the URL
    says. Fail closed on unparseable URLs."""
    ep = cfg.endpoint_for(backend_name)
    return (ep is not None and ep.type == "ollama"
            and is_loopback_url(ep.base_url))


def _notes_context(prompt: str, cfg: Config, backend_name: str,
                   out: Output) -> str:
    """Budgeted vault excerpts for a loopback endpoint only; '' else."""
    if not cfg.has_permission("notes_read") \
            or not _private_context_allowed(cfg, backend_name):
        if cfg.has_permission("notes_read"):
            out.verbose_line(
                "notes context: withheld "
                f"(endpoint {cfg.base_url} is "
                f"{endpoint_label(cfg.base_url)}, not loopback)")
        return ""
    try:
        block = KnowledgeNotesPlugin().context(cfg, prompt, max_chars=2000)
    except (PermissionError, ValueError, OSError):
        return ""
    if block:
        out.verbose_line(
            "notes context: vault excerpts included "
            f"(loopback endpoint {cfg.base_url})")
        return f"\n--- notes context (cite filenames) ---\n{block}\n"
    return ""


_TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text", ".org", ".rst",
                  ".csv", ".tsv", ".rules", ".ledger", ".journal",
                  ".toml", ".json", ".yaml", ".yml", ".ini", ".cfg",
                  ".py", ".sh", ".bash", ".zsh", ".log"}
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
            route_info, backend: Any | None, metrics: Metrics,
            session: Session | None = None) -> Metrics:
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
    conversation = render_context(session) if session else ""
    try:
        reply = stream_or_generate(
            backend,
            "You are aia, a local workstation assistant. Answer the "
            "request directly and concisely. Use only the context "
            "below when it is provided, cite filenames like [name.md], "
            "and say plainly if the context does not cover something. "
            "Do not propose commands.\n"
            f"{conversation}"
            f"\n--- context ---\n{context or '(none)'}\n"
            f"\nRequest: {prompt}",
            model=route_info.model, think=cfg.think,
            enabled=cfg.stream and not out.json_mode,
            on_chunk=out.token if cfg.stream and not out.json_mode else None)
    except (OllamaUnavailable, ModelNotFoundError) as exc:
        out.error(str(exc))
        metrics.failed += 1
        out.summary(metrics)
        return metrics
    if cfg.stream and not out.json_mode:
        out.line()  # newline after streamed tokens
    else:
        out.line(reply.strip())
    out.event("answer", text=reply.strip())
    if session is not None:
        record_turn(session, prompt, reply.strip(), code=0)
    metrics.applied = 1
    out.summary(metrics)
    return metrics


def _parse_llm_json(reply: str) -> Any:
    """Parse a plan reply, tolerating fences, prose, literal newlines
    inside strings, and trailing commas -- the usual small-model slips."""
    text = reply.strip()
    if "```" in text:
        text = re.sub(r"```(?:json)?\s*", "", text).replace("```", "")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    candidate = text[start:end + 1]
    for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
        try:
            return json.loads(attempt, strict=False)
        except json.JSONDecodeError:
            continue
    return json.loads(candidate, strict=False)  # raise the real error


def _ask_llm(prompt: str, targets: list[Path], cfg: Config, out: Output,
             route_info, backend: Any | None,
             history: str = "", session: Session | None = None) -> Plan:
    """LLM round-trip -> validated Plan, one repair retry on bad JSON.

    ``history`` carries prior steps' observations for multi-step work.
    """
    # Piped stdin is task context, read only now (non-blocking) so it is
    # not consumed before an approval gate that needs the same stdin.
    if not sys.stdin.isatty() and not history:
        try:
            import select
            if select.select([sys.stdin], [], [], 0.0)[0]:
                if stdin_text := sys.stdin.read():
                    prompt = f"{prompt}\n--- stdin ---\n{stdin_text}"
        except (OSError, ValueError):
            pass
    hint = ("This is multi-step work: reply with a script plan, or one "
            "step at a time with more_steps."
            if MULTI_STEP.search(prompt) else
            "Prefer a one-liner; use a script only if truly multi-step.")
    backend = backend or load_backend(route_info.backend, cfg)
    base = (f"{SYSTEM_PROMPT}\n{hint}\nTargets: {targets}"
            f"{render_context(session) if session else ''}"
            f"{_notes_context(prompt, cfg, route_info.backend, out)}"
            f"\nTask: {prompt}")
    if history:
        base += f"\n\n--- steps so far ---\n{history}\nNext step or done:"
    last_error: Exception | None = None
    for attempt in range(2):
        ask = base if attempt == 0 else (
            f"{base}\n\nYour previous reply was not valid JSON "
            f"({last_error}). Reply with ONLY the JSON object, "
            "properly escaped.")
        reply = backend.generate(ask, model=route_info.model,
                                 think=cfg.think)
        try:
            return validate_intent(
                prompt, plan_from_llm(_parse_llm_json(reply), targets))
        except (ValueError, KeyError, IndexError) as exc:
            last_error = exc
            out.verbose_line(f"plan reply invalid ({exc}); "
                             + ("asking model to repair" if attempt == 0
                                else "giving up"))
    raise ValueError(str(last_error))


def _write_file(prompt: str, targets: list[Path], cfg: Config, out: Output,
                route_info, backend: Any | None, metrics: Metrics,
                dry_run: bool, input_fn,
                session: Session | None = None) -> Metrics:
    """'write a ... file' -> generate content, gate, write atomically.

    Output path: an explicit filename in the prompt, else the first
    attached file's stem with the requested suffix, else aia-output.
    Existing files are never overwritten without the gate saying so
    (auto-approve counts; the card shows OVERWRITE plainly).
    """
    backend = backend or load_backend(route_info.backend, cfg)
    context = _answer_context(prompt, targets, cfg, route_info.backend,
                              out, max_chars=6000)
    # Attached files ride in the prompt from the shell; also read any
    # explicit targets the suffix filter missed (e.g. .csv samples).
    for target in targets:
        if target.is_file() and target.name not in context:
            try:
                context += (f"\n\n[{target.name}]\n"
                            + target.read_text(encoding="utf-8",
                                               errors="replace")[:3000])
            except OSError:
                pass
    conversation = render_context(session) if session else ""
    streamed = cfg.stream and not out.json_mode
    try:
        reply = stream_or_generate(
            backend,
            "You are aia, a local workstation assistant. Produce ONLY "
            "the file content requested -- no prose, no markdown "
            "fences, no explanation. Base it on the context (sample "
            "data) when provided; use placeholder account names only "
            "where the context gives none.\n"
            f"{conversation}"
            f"\n--- context ---\n{context or '(none)'}\n"
            f"\nRequest: {prompt}",
            model=route_info.model, think=cfg.think, enabled=streamed,
            on_chunk=out.token if streamed else None)
    except (OllamaUnavailable, ModelNotFoundError) as exc:
        out.error(str(exc))
        metrics.failed += 1
        out.summary(metrics)
        return metrics
    content = reply.strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-z]*\n?|```$", "", content,
                         flags=re.IGNORECASE).strip()
    if not content:
        out.error("model produced no file content; nothing written")
        metrics.failed += 1
        out.summary(metrics)
        return metrics
    destination = _write_destination(prompt, targets)
    if not cfg.is_allowed(destination):
        out.error(f"{destination} is outside the allowed scope; "
                  "nothing written")
        metrics.failed += 1
        out.summary(metrics)
        return metrics
    exists = destination.exists()
    planned = Plan(kind="oneliner", command=f"write {destination}",
                   targets=[destination],
                   summary=(f"{'OVERWRITE' if exists else 'Write'} "
                            f"{destination.name} ({len(content)} chars)"),
                   destructive=exists, requires_approval=True)
    if streamed:
        out.line()
    else:
        out.line(content)
    if session is not None:
        record_turn(session, prompt, f"wrote {destination.name} "
                    f"({len(content)} chars)")
    if dry_run:
        out.approval_card(planned, Path.cwd())
        out.line("dry-run: nothing written")
        metrics.skipped = 1
        out.summary(metrics)
        return metrics
    code = _gate_write(planned, cfg, out, input_fn)
    if code == 0:
        tmp = destination.with_suffix(destination.suffix + ".aia-tmp")
        tmp.write_text(content + "\n", encoding="utf-8")
        tmp.replace(destination)
        out.ok(f"wrote {destination}")
        metrics.applied = 1
    elif planned.decision in ("n", "s") or code == 130:
        metrics.skipped = 1
    else:
        metrics.failed = 1
    out.summary(metrics)
    return metrics


def _gate_write(planned: Plan, cfg: Config, out: Output, input_fn) -> int:
    from .executor import approval_gate
    if cfg.auto_approve or not cfg.require_approval:
        out.approval_card(planned, Path.cwd())
        out.warn("auto-approved (--auto-approve)" if cfg.auto_approve
                 else "approval not required by config")
        planned.decision = "y"
        return 0
    decision = approval_gate(planned, cfg, out, input_fn)
    planned.decision = decision
    return 0 if decision == "y" else 130


def _write_destination(prompt: str, targets: list[Path]) -> Path:
    named = re.search(r"\b([\w./~-]+\.[a-z0-9]{1,8})\b", prompt)
    suffix_match = re.search(r"\.([a-z0-9]{1,8})\b", prompt)
    attached = [t for t in targets if t.is_file()]
    if named and not (attached and named.group(1) == attached[0].name):
        path = Path(named.group(1)).expanduser()
        return path if path.is_absolute() else Path.cwd() / path
    suffix = f".{suffix_match.group(1)}" if suffix_match else ".txt"
    if attached:
        return attached[0].with_suffix(suffix) \
            if attached[0].suffix != suffix else \
            attached[0].with_name(attached[0].stem + "-out" + suffix)
    return Path.cwd() / f"aia-output{suffix}"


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
                       metrics, session=session)
    if WRITE_FILE.search(prompt):
        out.verbose_line("write-file request: generating content, "
                         "gated before writing")
        metrics.planned += 1
        return _write_file(prompt, targets, cfg, out, route_info, backend,
                           metrics, dry_run, input_fn, session=session)
    planned = plan(prompt, targets, cfg)
    if planned.kind != "tool" or planned.command != prompt.strip():
        # Local planner already has an executable plan: single step.
        metrics.planned += 1
        code = run_plan(planned, cfg, out, input_fn=input_fn,
                        dry_run=dry_run)
        _record(metrics, planned, code)
        record_turn(session, prompt, code=code)
        out.summary(metrics)
        return metrics
    # Tool-calling loop first when the backend supports it: model
    # proposes tool calls (built-ins + MCP), aia gates + executes.
    # None means unavailable -> JSON-plan loop below, unchanged.
    from .tools import build_registry
    registry = build_registry(cfg)
    try:
        tool_result = run_tool_loop(
            prompt, targets, cfg, out,
            backend or load_backend(route_info.backend, cfg),
            route_info.model, registry,
            context=(render_context(session) if session else "")
            + _notes_context(prompt, cfg, route_info.backend, out),
            allow_private=_private_context_allowed(cfg, route_info.backend),
            dry_run=dry_run, input_fn=input_fn)
    except (OllamaUnavailable, ModelNotFoundError) as exc:
        out.error(str(exc))
        metrics.failed += 1
        record_turn(session, prompt, code=1)
        out.summary(metrics)
        return metrics
    except Exception:  # noqa: BLE001 -- stub/unknown backend
        tool_result = None  # stub/unknown backend: JSON loop reports it
    finally:
        registry.close()
    if tool_result is not None:
        metrics.planned += tool_result.planned
        metrics.applied += tool_result.applied
        metrics.failed += tool_result.failed
        metrics.skipped += tool_result.skipped
        record_turn(session, prompt, tool_result.summary,
                    code=0 if tool_result.failed == 0 else 1)
        out.summary(metrics)
        return metrics
    # Agent loop: plan -> gate -> execute -> observe -> next step,
    # until the model says done, a step is refused, or max_steps hits.
    # A failed step is fed back for one corrected attempt per round.
    history = ""
    code = 0
    for step in range(1, cfg.max_steps + 1):
        try:
            planned = _ask_llm(prompt, targets, cfg, out, route_info,
                               backend, history=history, session=session)
        except (OllamaUnavailable, ModelNotFoundError) as exc:
            out.error(str(exc))
            metrics.failed += 1
            break
        except (ValueError, KeyError, IndexError) as exc:
            out.error(f"LLM reply was not a valid plan ({exc}); "
                      "nothing executed")
            metrics.failed += 1
            break
        except Exception as exc:  # stub backend etc.
            out.warn(f"backend {route_info.backend} unavailable ({exc})")
            metrics.failed += 1
            break
        if planned.kind == "done":
            out.ok(planned.summary)
            if step > 1 and code == 0:
                metrics.applied = max(metrics.applied, 1)
            break
        metrics.planned += 1
        out.verbose_line(f"step {step}/{cfg.max_steps}: {planned.summary}")
        code = run_plan(planned, cfg, out, input_fn=input_fn,
                        dry_run=dry_run)
        if dry_run or planned.decision in ("n", "s") or code == 130:
            metrics.skipped = 1
            break
        if code == 0:
            metrics.applied += 1
        history += (f"\nStep {step}: {planned.summary}\n"
                    f"Command: {planned.command}\nExit code: {code}\n"
                    f"Output:\n{planned.output or '(none)'}\n")
        if code != 0 and step == cfg.max_steps:
            metrics.failed += 1
            break
        if not planned.more_steps and code == 0:
            break
        if step == cfg.max_steps:
            out.warn(f"stopped at max_steps={cfg.max_steps}; "
                     "raise with --max-steps or /steps")
            metrics.failed += 1 if code else 0
    record_turn(session, prompt, code=code)
    out.summary(metrics)
    return metrics


def _record(metrics: Metrics, planned: Plan, code: int) -> None:
    if planned.decision in ("n", "s"):
        metrics.skipped = 1
    else:
        metrics.applied = 1 if code == 0 else 0
        metrics.failed = 0 if code == 0 else 1
        metrics.skipped = 1 if code == 130 else 0
