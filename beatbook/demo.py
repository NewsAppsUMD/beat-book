"""
demo.py
-------
The hosted demo: what differs when the app serves strangers instead of the
person running it. Everything here is off unless DEMO_MODE=1.

A visitor pays for their own Claude use. Their Anthropic key comes with each
request that needs it, is held in memory while their job runs, and is never
written to disk or logged.

A visitor gets in with an invite code, which gives their browser a workspace
of its own (see library/store.py) and a signed cookie naming it. ``Gate``
turns that cookie into the request's workspace and lets nothing else through.
Workspaces are deleted after a period without use. Limits on uploads and
books keep one small server usable by everyone."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from collections import deque
from typing import Callable, Deque, Dict, Iterable, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.requests import HTTPConnection

from beatbook.library import store
from beatbook.paths import data_dir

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


# ── Limits ───────────────────────────────────────────────────────────────────

# Each can be changed with an environment variable: DEMO_MAX_FILES=10.
LIMITS = {
    "MAX_FILE_MB": 5,
    "MAX_UPLOAD_MB": 20,         # one upload, all files together
    "MAX_FILES": 25,
    "MAX_URLS": 10,
    "MAX_STORIES": 150,          # in one book, including stories added later
    "MAX_STORY_CHARS": 2_000_000,  # the text of those stories together
    "MAX_OCR_PAGES": 20,         # per scanned PDF
    "MAX_BOOKS": 3,              # per workspace
    "MAX_QUEUE": 8,              # books waiting or running, all visitors
    "MAX_WORKSPACES": 300,
    "WORKSPACE_DAYS": 7,         # deleted after this long without use
    # The host pays for embeddings. Past these, new work waits until tomorrow
    # (UTC); work already started finishes, so a day can run a little over.
    "EMBED_TOKENS_PER_WORKSPACE": 3_000_000,
    "EMBED_TOKENS_PER_DAY": 20_000_000,
}


def limit(name: str) -> int:
    try:
        return int(os.environ.get(f"DEMO_{name}") or LIMITS[name])
    except ValueError:
        return LIMITS[name]


class LimitReached(Exception):
    """A demo limit stops this request; the message is for the visitor."""


def check(ok: bool, message: str) -> None:
    if enabled() and not ok:
        raise LimitReached(message)


def check_upload(files: int, urls: int) -> None:
    check(files <= limit("MAX_FILES"), f"This demo takes up to {limit('MAX_FILES')} files at a time.")
    check(urls <= limit("MAX_URLS"), f"This demo takes up to {limit('MAX_URLS')} links at a time.")


def check_stories(stories: Iterable[dict], already: int = 0) -> None:
    stories = list(stories)
    most = limit("MAX_STORIES")
    check(len(stories) + already <= most,
          f"This demo builds a book from up to {most} stories. You have {len(stories) + already}; leave some out.")
    check(sum(len(s.get("content") or "") for s in stories) <= limit("MAX_STORY_CHARS"),
          f"These stories are too long for the demo, which takes up to {limit('MAX_STORY_CHARS'):,} "
          "characters in all. Leave some out.")


# ── What the host pays for ───────────────────────────────────────────────────

class _EmbedSpend:
    """Embedding tokens sent today, in all and by workspace. Kept in a file so
    a restart doesn't start the day again."""

    def __init__(self):
        self._lock = threading.Lock()

    def _today(self) -> dict:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        try:
            saved = json.loads(self._path().read_text())
            if saved["day"] == day:
                return saved
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {"day": day, "total": 0, "workspaces": {}}

    @staticmethod
    def _path():
        return data_dir() / "embed_spend.json"

    def add(self, workspace_id: str, tokens: int) -> None:
        with self._lock:
            today = self._today()
            today["total"] += tokens
            today["workspaces"][workspace_id] = today["workspaces"].get(workspace_id, 0) + tokens
            tmp = self._path().with_suffix(".tmp")
            tmp.write_text(json.dumps(today))
            tmp.replace(self._path())

    def check(self, workspace_id: str) -> None:
        with self._lock:
            today = self._today()
        check(today["total"] < limit("EMBED_TOKENS_PER_DAY"),
              "The demo has done all it can for today. Try again tomorrow.")
        check(today["workspaces"].get(workspace_id, 0) < limit("EMBED_TOKENS_PER_WORKSPACE"),
              "You've used today's share of the demo. Try again tomorrow.")


embed_spend = _EmbedSpend()


def embed_meter(ws: store.Workspace) -> Optional[Callable[[int], None]]:
    """What to tell about a workspace's embedding use; None outside the demo."""
    return (lambda tokens: embed_spend.add(ws.id, tokens)) if enabled() else None


# ── The gate ─────────────────────────────────────────────────────────────────

COOKIE = "beatbook_workspace"
# A page on another site can't send this header, so it can't act for a visitor.
APP_HEADER = "x-beatbook"
_OPEN_PATHS = {"/", "/healthz", "/api/enter", "/api/demo-config", "/api/version", "/favicon.ico"}
_TOUCH_EVERY = 600.0             # seconds between notes that a workspace is in use
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
}


def _secret() -> bytes:
    """What signs the cookies: SESSION_SECRET, or one made once and kept with the data."""
    given = (os.environ.get("SESSION_SECRET") or "").strip()
    if given:
        return given.encode()
    path = data_dir() / "session_secret"
    try:
        return path.read_bytes()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = secrets.token_hex(32).encode()
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(fresh)
        return fresh


def sign(workspace_id: str) -> str:
    return f"{workspace_id}.{hmac.new(_secret(), workspace_id.encode(), hashlib.sha256).hexdigest()}"


def _visitor_workspace(conn: HTTPConnection) -> Optional[store.Workspace]:
    value = conn.cookies.get(COOKIE) or ""
    workspace_id = value.partition(".")[0]
    if not workspace_id or not hmac.compare_digest(value.encode(), sign(workspace_id).encode()):
        return None
    return store.workspace(workspace_id)


def _last_used(ws: store.Workspace) -> float:
    try:
        return (ws.output_dir / ".last_used").stat().st_mtime
    except OSError:
        return 0.0


def touch(ws: store.Workspace) -> None:
    if time.time() - _last_used(ws) > _TOUCH_EVERY:
        (ws.output_dir / ".last_used").write_text("")


def expires_at(ws: store.Workspace) -> float:
    return _last_used(ws) + limit("WORKSPACE_DAYS") * 86400


def expired_workspaces() -> list[store.Workspace]:
    return [ws for ws in store.all_workspaces() if expires_at(ws) < time.time()]


class _TooLarge(Exception):
    pass


class Gate:
    """ASGI middleware. In the demo, every request but the front page and its
    scripts needs a workspace cookie; one that changes anything needs the
    app's header too, and its body is cut off at the upload limit."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not enabled():
            return await self.app(scope, receive, send)
        conn = HTTPConnection(scope)
        ws = _visitor_workspace(conn)
        if ws is not None:
            touch(ws)
            scope.setdefault("state", {})["workspace"] = ws

        if scope["type"] == "websocket":
            origin = urlparse(conn.headers.get("origin") or "").netloc
            if ws is None or (origin and origin != conn.headers.get("host")):
                await receive()
                return await send({"type": "websocket.close", "code": 1008})
            return await self.app(scope, receive, send)

        async def send_secured(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": list(message.get("headers") or []) + [
                    (k.lower().encode(), v.encode()) for k, v in _SECURITY_HEADERS.items()]}
            await send(message)

        async def refuse(status: int, error: str, code: str):
            await JSONResponse({"error": error, "code": code}, status_code=status)(scope, receive, send_secured)

        path, changes = scope["path"], scope["method"] not in ("GET", "HEAD", "OPTIONS")
        if ws is None and path not in _OPEN_PATHS and not path.startswith("/static/"):
            return await refuse(401, "Enter an invite code to use this demo.", "gate")
        if changes and conn.headers.get(APP_HEADER) != "1":
            return await refuse(403, "This request did not come from the app.", "origin")

        most = (limit("MAX_UPLOAD_MB") + 1) * 1_048_576     # 1 MB for the form around the files
        too_large = f"That is more than the {limit('MAX_UPLOAD_MB')} MB this demo takes at a time."
        declared = conn.headers.get("content-length") or "0"
        if not declared.isdigit() or int(declared) > most:
            return await refuse(413, too_large, "limit")

        seen, over, started = 0, False, False

        async def receive_capped():
            nonlocal seen, over
            message = await receive()
            seen += len(message.get("body") or b"")
            if seen > most:
                over = True
                raise _TooLarge()
            return message

        async def send_unless_over(message):
            nonlocal started
            if over and not started:
                return                  # the app's own error for the cut-off body
            started = True
            await send_secured(message)

        try:
            await self.app(scope, receive_capped, send_unless_over)
        except _TooLarge:
            pass
        if over and not started:
            await refuse(413, too_large, "limit")


# ── Getting in ───────────────────────────────────────────────────────────────

router = APIRouter()
_WINDOW, _MAX_WRONG = 900.0, 20
_wrong_codes: Dict[str, Deque[float]] = {}


def _address(request: Request) -> str:
    # Fly sets this header itself, so it is trusted only when running there.
    if os.environ.get("FLY_APP_NAME"):
        return request.headers.get("fly-client-ip") or "unknown"
    return request.client.host if request.client else "unknown"


def _too_many_wrong(address: str) -> bool:
    cutoff = time.time() - _WINDOW
    for a in [a for a, times in _wrong_codes.items() if times[-1] < cutoff]:
        del _wrong_codes[a]
    return sum(t >= cutoff for t in _wrong_codes.get(address, ())) >= _MAX_WRONG


def _code_ok(given: str) -> bool:
    codes = [c.strip() for c in (os.environ.get("INVITE_CODES") or "").split(",") if c.strip()]
    given_bytes = given.strip().casefold().encode()
    # Compares against every code, so timing says nothing about which is close.
    return any([hmac.compare_digest(given_bytes, c.casefold().encode()) for c in codes])


class EnterRequest(BaseModel):
    code: str = ""


@router.post("/api/enter")
async def enter(body: EnterRequest, request: Request):
    if not enabled():
        return JSONResponse({"error": "Not found."}, status_code=404)
    address = _address(request)
    if _too_many_wrong(address):
        return JSONResponse({"error": "Too many wrong codes. Try again in 15 minutes.", "code": "gate"},
                            status_code=429)
    if not _code_ok(body.code):
        _wrong_codes.setdefault(address, deque(maxlen=_MAX_WRONG)).append(time.time())
        return JSONResponse({"error": "That invite code isn't right.", "code": "gate"}, status_code=401)
    ws = _visitor_workspace(request)
    if ws is None:
        check(len(store.all_workspaces()) < limit("MAX_WORKSPACES"), "The demo is full right now. Try again tomorrow.")
        ws = store.workspace(uuid.uuid4().hex, create=True)
        touch(ws)
    response = JSONResponse({"ok": True})
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, sign(ws.id), max_age=30 * 86400, httponly=True, samesite="lax", secure=https)
    return response


@router.get("/api/demo-config")
async def demo_config(request: Request):
    """Whether this is the demo and, if so, its limits and this visitor's standing."""
    if not enabled():
        return JSONResponse({"demo": False})
    ws = _visitor_workspace(request)
    return JSONResponse({"demo": True, "entered": ws is not None, "expires_at": expires_at(ws) if ws else None,
                         "limits": {name.lower(): limit(name) for name in LIMITS}},
                        headers={"Cache-Control": "no-store"})


@router.get("/healthz")
async def healthz():
    return JSONResponse({"ok": True})
