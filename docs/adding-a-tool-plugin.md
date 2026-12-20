# Adding a tool plugin (vibe-coding guide)

Two ways to give the model a new tool, smallest first:

1. **An MCP server already does it** → config only, see
   `docs/mcp-servers.md`. Prefer this.
2. **Built-in tool** → one small module implementing `ToolProvider`,
   registered in `tools/__init__.py:build_registry()`.

Both sit behind the same interface, so the agent loop, approval gate,
namespacing, and Ollama schema come free.

## The contract

`src/ai_apply/tools/provider.py`:

```python
class ToolProvider(ABC):
    name: str                       # namespace prefix, e.g. "weather"
    def list_tools(self, cfg) -> list[ToolSpec]: ...
    def call(self, cfg, tool, args) -> Any: ...   # tool = local name
    def close(self) -> None: ...                  # optional cleanup
```

`ToolSpec(provider, local_name, description, parameters, risk,
private_context=False)` — `parameters` is JSON Schema
(`{"type": "object", "properties": {...}, "required": [...]}`), the
model sees the tool as `<provider>__<local_name>`, and `risk` drives
the approval gate: `READ` runs ungated in default mode, `MODIFY` /
`DESTRUCTIVE` / `SYSTEM` gate. Set `private_context=True` if results
must never leave the workstation — the registry then hides the tool
entirely from non-loopback model endpoints.

## Worked minimal example

`src/ai_apply/tools/weather_provider.py` (illustrative):

```python
"""Weather tool: read-only, no network in this sketch."""
from __future__ import annotations

from typing import Any

from ..config import Config
from ..plugins.base import RiskLevel
from .provider import ToolProvider, ToolSpec


class WeatherToolProvider(ToolProvider):
    name = "weather"

    def list_tools(self, cfg: Config) -> list[ToolSpec]:
        if not cfg.has_permission("network_llm"):
            return []  # permission off -> tool invisible to the model
        return [ToolSpec(
            provider=self.name, local_name="forecast",
            description="Forecast for a city (today + tomorrow)",
            parameters={"type": "object", "properties": {
                "city": {"type": "string"}}, "required": ["city"]},
            risk=RiskLevel.READ)]

    def call(self, cfg: Config, tool: str, args: dict[str, Any]) -> Any:
        if tool != "forecast":
            raise ValueError(f"unknown weather tool: {tool!r}")
        city = str(args["city"])          # validate model input;
        return {"city": city, "today": "sunny"}  # never trust it raw
```

Register it in `tools/__init__.py:build_registry()`:

```python
providers.append(WeatherToolProvider())
```

Verify and test:

```bash
aia tools    # weather__forecast [read/auto] should be listed
```

```python
# tests/test_weather_tool.py
def test_forecast(tmp_path):
    cfg = Config()
    provider = WeatherToolProvider()
    assert provider.list_tools(cfg) == []        # permission off
    cfg.permissions["network_llm"] = True
    assert provider.call(cfg, "forecast", {"city": "Wylie"})["today"]
```

## Existing plugin instead?

Plugins under `src/ai_apply/plugins/` (filesystem, notes, clipboard,
getent, exporter) already expose tools via `BuiltinPluginProvider` —
adding a `ToolDef` + an `execute()` branch there is enough; per-tool
risk overrides live in `tools/provider.py:_TOOL_RISK`.

## Invariants (do not break)

1. **Gate before mutation.** Risk honestly; when unsure, `MODIFY`.
2. **Validate model input** in `call()` — args are untrusted.
   Scope-check paths with `cfg.is_allowed()`, check permissions with
   `cfg.has_permission()` / plugin `check_permission()`.
3. **Private results** (vault, clipboard, credentials) →
   `private_context=True`. Never log secrets.
4. **Fail plainly.** Raise with an actionable message; the loop feeds
   it back to the model and shows it to the user. No silent retries.
5. **Small modules.** ~120–250 lines, cap 300. Shared logic goes in
   `lib/` or `tools/provider.py`, never copy-pasted between providers.
6. **Tests beside the code**, fake backends/servers only; say plainly
   in ROADMAP.md what still needs a workstation check.
