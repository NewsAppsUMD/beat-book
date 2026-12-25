"""
model_caps.py
-------------
What each Claude model accepts in a request, and the settings that pick the
models and how hard they think.

Newer models (Sonnet 5.5/5.6, Opus 5.5/5.6, Fable) always think, take an
``effort`` level in place of a thinking switch, and reject three things the
older code sent: a forced ``tool_choice``, sampling parameters such as
``temperature``, and ``thinking: disabled``. ``caps(model)`` says which rules a
model follows, so request-building code asks here and never tests model names
itself.

Env vars:
- ANTHROPIC_WRITE_MODEL     the model that writes the book (default claude-sonnet-5-6)
- ANTHROPIC_RESEARCH_MODEL  the model that does web research (default: the write model)
- ANTHROPIC_EFFORT          low | medium | high | xhigh | max (default low)
- ANTHROPIC_REFUSAL_FALLBACK  "off" to see a refusal instead of retrying on an older model
"""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

DEFAULT_WRITE_MODEL = "claude-sonnet-5-6"
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "low"

# Thinking counts against max_tokens even though it isn't returned. Callers
# pass a budget sized for the answer; this much is added for the thinking.
THINKING_HEADROOM = {"low": 4000, "medium": 8000, "high": 16000, "xhigh": 32000, "max": 32000}
MAX_OUTPUT_TOKENS = 128_000

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass(frozen=True)
class Caps:
    thinks: bool                 # thinks unless told not to, so max_tokens needs headroom
    takes_effort: bool           # accepts output_config.effort
    allows_forced_tool: bool     # accepts tool_choice {"type": "tool"|"any"}
    allows_sampling: bool        # accepts temperature / top_p / top_k
    system_messages: bool        # accepts {"role": "system"} inside messages
    server_fallback: bool        # a declined request can be retried on an older model server-side
    known: bool = True


_LEGACY = Caps(thinks=False, takes_effort=False, allows_forced_tool=True, allows_sampling=True,
               system_messages=False, server_fallback=False)
_NEWEST = Caps(thinks=True, takes_effort=True, allows_forced_tool=False, allows_sampling=False,
               system_messages=True, server_fallback=True)

_ID_RE = re.compile(r"claude-(opus|sonnet|haiku|fable|mythos)-(\d+)(?:-(\d{1,2}))?(?:-|$)")


def _family_version(model: str) -> Optional[tuple]:
    # Cloud ids carry a prefix (us.anthropic.claude-…); search, don't match.
    m = _ID_RE.search((model or "").strip().lower())
    if not m:
        return None
    return m.group(1), (int(m.group(2)), int(m.group(3) or 0))


def caps(model: str) -> Caps:
    """The request rules ``model`` follows. An id this table doesn't know is
    assumed to be newer than it, and so to follow the newest rules, but with no
    server-side fallback, which an unknown model may not have."""
    parsed = _family_version(model)
    if parsed is None:
        return Caps(**{**_NEWEST.__dict__, "server_fallback": False, "known": False})
    family, version = parsed
    if family in ("fable", "mythos"):
        return Caps(**{**_NEWEST.__dict__, "server_fallback": version >= (5, 1)})
    if version <= (4, 6):
        return _LEGACY
    if family == "haiku":
        # Haiku 5.5: thinks by default and takes effort, still allows a forced tool.
        return Caps(thinks=True, takes_effort=True, allows_forced_tool=True, allows_sampling=False,
                    system_messages=True, server_fallback=False)
    if version >= (5, 5):
        return _NEWEST
    # Opus 4.7 / 4.8 / 5 and Sonnet 5: effort and no sampling, forced tools still allowed.
    return Caps(thinks=version >= (5, 0), takes_effort=True, allows_forced_tool=True,
                allows_sampling=False, system_messages=family == "opus" and version >= (4, 8),
                server_fallback=family == "opus" and version >= (5, 0))


# ── Settings ─────────────────────────────────────────────────────────────────

def write_model() -> str:
    return (os.environ.get("ANTHROPIC_WRITE_MODEL") or "").strip() or DEFAULT_WRITE_MODEL


def research_model() -> str:
    return (os.environ.get("ANTHROPIC_RESEARCH_MODEL") or "").strip() or write_model()


def effort() -> str:
    """The effort level for models that take one. An unrecognized value falls
    back to the default; a typo should not make a build think harder."""
    value = (os.environ.get("ANTHROPIC_EFFORT") or "").strip().lower()
    return value if value in EFFORT_LEVELS else DEFAULT_EFFORT


def effort_for(model: str) -> Optional[str]:
    """The effort ``model`` will run at, or None if it takes none."""
    return effort() if caps(model).takes_effort else None


def refusal_fallback_on() -> bool:
    return (os.environ.get("ANTHROPIC_REFUSAL_FALLBACK") or "").strip().lower() not in {"0", "off", "false", "no"}


def needs_data_retention(model: str) -> bool:
    """Opus 5.6 and Fable are refused for accounts on zero data retention."""
    parsed = _family_version(model)
    if parsed is None:
        return False
    family, version = parsed
    return family in ("fable", "mythos") or (family == "opus" and version >= (5, 6))


# ── Request shaping ──────────────────────────────────────────────────────────

def padded_max_tokens(model: str, max_tokens: int) -> int:
    """``max_tokens`` with room for thinking on a model that thinks."""
    if not caps(model).thinks:
        return max_tokens
    return min(MAX_OUTPUT_TOKENS, max_tokens + THINKING_HEADROOM[effort()])


def request_extras(model: str) -> Dict[str, Any]:
    """The request fields that set how much ``model`` thinks. Empty for a
    model that takes no effort level."""
    if not caps(model).takes_effort:
        return {}
    return {"output_config": {"effort": effort()}}


def fallback_extras(model: str) -> Dict[str, Any]:
    """Fields that let the API retry a declined request on an older model.
    They are only accepted on the beta messages endpoint."""
    if not (caps(model).server_fallback and refusal_fallback_on()):
        return {}
    return {"betas": [FALLBACK_BETA], "fallbacks": "default"}


def call_tool_line(name: str) -> str:
    return f"Call the `{name}` tool now. Reply with that tool call and nothing else."


def strict_tool(tool: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of ``tool`` with ``strict: true``, when its schema is simple
    enough to qualify as it stands: a flat object whose every property is
    required. Otherwise the tool unchanged. Strict keeps the arguments valid
    now that the call itself can't be forced."""
    schema = tool.get("input_schema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return tool
    props = schema.get("properties") or {}
    if set(props) != set(schema.get("required") or []):
        return tool
    for spec in props.values():
        kind = spec.get("type") if isinstance(spec, dict) else None
        items = spec.get("items") if isinstance(spec, dict) else None
        if kind not in ("string", "integer", "number", "boolean", "array"):
            return tool
        if kind == "array" and not (isinstance(items, dict)
                                    and items.get("type") in ("string", "integer", "number", "boolean")):
            return tool
    out = copy.deepcopy(tool)
    out["input_schema"]["additionalProperties"] = False
    out["strict"] = True
    return out


def unforce_tool(tools: list, tool_choice: Optional[dict]) -> tuple:
    """For a model that rejects a forced tool call: ``(tools, tool_choice,
    line)`` where the choice is ``auto``, the named tool is strict where it
    can be, and ``line`` is the instruction to add to the request. Requests
    that force nothing come back unchanged with ``line`` None."""
    if not tool_choice or tool_choice.get("type") not in ("tool", "any"):
        return tools, tool_choice, None
    name = tool_choice.get("name")
    if not name:                                   # "any": one tool or several
        names = [t.get("name") for t in tools or [] if t.get("name")]
        line = ("Call one of your tools now. Reply with that tool call and nothing else."
                if len(names) != 1 else call_tool_line(names[0]))
        return tools, {"type": "auto"}, line
    return ([strict_tool(t) if t.get("name") == name else t for t in tools or []],
            {"type": "auto"}, call_tool_line(name))
