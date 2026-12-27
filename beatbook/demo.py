"""
demo.py
-------
The hosted demo: what differs when the app serves strangers instead of the
person running it. Everything here is off unless DEMO_MODE=1.

A visitor pays for their own Claude use. Their Anthropic key comes with each
request that needs it, is held in memory while their job runs, and is never
written to disk or logged.
"""

from __future__ import annotations

import os
import re

from starlette.requests import HTTPConnection

KEY_HEADER = "x-anthropic-key"
# Anything else is refused before it reaches an HTTP library, whose error for
# a malformed header value would quote the key.
_KEY_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]{16,300}")

# The host's own credentials for services a visitor's work must not be billed
# to. Embeddings (OPENAI_API_KEY, JINA_API_KEY) are the host's to pay for.
_HOST_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "FIRECRAWL_API_KEY",
              "OLLAMA_API_KEY", "OLLAMA_SEARCH_API_KEY")


class KeyRequired(Exception):
    """The request needs the visitor's Anthropic key and has no usable one."""


def enabled() -> bool:
    return (os.environ.get("DEMO_MODE") or "").strip().lower() in {"1", "true", "yes", "on"}


def configure() -> None:
    """Called at startup: drop the host's keys from this process, so no code
    path can fall back to them, and run chat and research on Claude."""
    if not enabled():
        return
    for name in _HOST_KEYS:
        if os.environ.pop(name, None):
            print(f"[demo] ignoring {name}: visitors use their own Anthropic key", flush=True)
    os.environ["CHAT_PROVIDER"] = os.environ["RESEARCH_PROVIDER"] = "anthropic"


def anthropic_key(conn: HTTPConnection) -> str:
    """The Anthropic key for this request: the server's own, or in the demo
    the visitor's. Used as a route dependency."""
    if not enabled():
        return os.environ.get("ANTHROPIC_API_KEY", "")
    key = (conn.headers.get(KEY_HEADER) or "").strip()
    if not _KEY_RE.fullmatch(key):
        raise KeyRequired("Enter your Anthropic API key to do this. It starts with sk-ant-.")
    return key
