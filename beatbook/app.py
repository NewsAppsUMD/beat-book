"""
app.py
------
FastAPI web app.

- POST /ingest             → upload files and/or URLs, run multi-format
                              extraction + LLM normalization, return a
                              preview of detected stories.
- POST /process            → run the embedding/clustering pipeline on a
                              confirmed (and optionally edited) story list.
                              Streams SSE progress; ends with a session_id.
- POST /books              → enqueue a beat book for background generation.
- GET  /books              → list saved beat books (sidebar + library).
- WS   /ws/books/{id}      → reconnectable progress stream for a generation.
- GET  /                   → serves the frontend.
"""

import asyncio
import contextlib
import io
import json
import os
import queue
import re
import shutil
import traceback
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import HTTPConnection
from pydantic import BaseModel, Field

# Load .env (a shell variable wins; differences are recorded, see env_settings).
from beatbook.providers.env_settings import ENV_OVERRIDES, is_secret as _is_secret, load_env
# .env sits in the repository root, one level above this package.
load_env(Path(__file__).resolve().parent.parent / ".env")


def _check_existing_books(ws=None) -> int:
    """Run the damaged-draft check on ready books built before it existed
    (records with no "warning" field), and again on flagged books so a
    corrected check can clear them. Returns how many it flagged."""
    from beatbook.writing.draft_check import check_draft
    ws = ws or store.DEFAULT
    flagged = 0
    for rec in ws.list_books():
        if rec.get("status") != "ready" or rec.get("warning") == "":
            continue
        stem = rec.get("stem", "")
        md = ws.output_dir / f"{stem}.md"
        if not md.exists():
            continue
        continuations, record = None, None
        manifest = ws.output_dir / f"{stem}.manifest.json"
        if manifest.exists():
            try:
                record = json.loads(manifest.read_text(encoding="utf-8"))
                continuations = ((record.get("agent") or {}).get("final_write") or {}).get("continuation_rounds")
            except (OSError, ValueError):
                record = None
        verdict = check_draft(md.read_text(encoding="utf-8"), int(rec.get("target_words") or 2000),
                              continuations=continuations)
        if record is not None and "draft_check" in record:
            record["draft_check"] = verdict      # the build record shows the same verdict
            manifest.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        ws.update_book(rec["id"], warning=" ".join(verdict["problems"]))
        flagged += 0 if verdict["ok"] else 1
    return flagged


def log_model_settings() -> None:
    """Print the models this server will use, and any .env setting a shell
    variable is overriding (values shown only for non-secrets)."""
    try:
        chat = get_chat_provider()
        print(f"[startup] chat: {type(chat).__name__} (writing {chat.agent_model}, exploring "
              f"{chat.explore_model}, labels {chat.label_model})", flush=True)
        if type(chat).__name__ == "AnthropicChatProvider":
            from beatbook.providers import model_caps
            from beatbook.providers.chat_provider import thinking_enabled
            level = model_caps.effort_for(chat.agent_model)
            if level:
                print(f"[startup] {chat.agent_model} always thinks; effort is {level} "
                      "(ANTHROPIC_EFFORT). ENABLE_THINKING has no effect on it.", flush=True)
            elif thinking_enabled():
                print(f"[startup] ENABLE_THINKING is on for {chat.agent_model}.", flush=True)
            for name in dict.fromkeys((chat.agent_model, model_caps.research_model())):
                if model_caps.needs_data_retention(name):
                    print(f"[startup] NOTE: {name} needs 30-day data retention on the Anthropic "
                          "account; requests fail under zero data retention.", flush=True)
    except Exception as e:
        print(f"[startup] chat provider not configured: {e}", flush=True)
    try:
        emb = get_embed_client()
        print(f"[startup] embeddings: {get_embed_provider()} {getattr(emb, 'model_name', '')}", flush=True)
    except Exception as e:
        print(f"[startup] embeddings not configured: {e}", flush=True)
    try:
        from beatbook.research.research_agent import research_provider as _research_provider
        _rp = _research_provider()
        print(f"[startup] research: {_rp['provider']} {_rp['model']}", flush=True)
    except Exception:
        pass
    for name in ENV_OVERRIDES:
        shown = "" if _is_secret(name) else f" ({os.environ.get(name)!r})"
        print(f"[startup] WARNING: {name} is set in the shell{shown} and overrides the "
              f"different value in .env. Unset it in this shell to use .env.", flush=True)

from beatbook.corpus.pipeline import run_pipeline, PipelineResult
from beatbook.writing.agent import _derive_filename
from beatbook.writing.prompts import LENGTH_PRESETS, DEFAULT_TARGET_WORDS
from beatbook.corpus.ingest import IngestedSource, ingest_file, ingest_url
from beatbook.providers.embed_client import (
    DEFAULT_OLLAMA_EMBED_MODEL,
    get_embed_client,
    get_embed_provider,
    jina_embed_model,
    list_ollama_models,
)
from beatbook.providers import embed_cache
from beatbook.providers.chat_provider import ChatProvider, get_chat_provider
from beatbook.research import page_fetcher
from beatbook import demo
from beatbook.jobs.egress import egress_summary
from beatbook.writing import custom_instructions
from beatbook.library import source_groups
from beatbook.library import store
from beatbook.jobs.worker import BookJob, generation_worker, jobs_ahead
from beatbook.jobs.update_job import UPDATE_KINDS

# ─────────────────────────────────────────────────────────────────────────────

# ── Background generation queue (single worker, one book at a time) ──────────
# Decoupled from any browser tab so generation survives a tab refresh/close.
# The queue + registry live in process memory, so the app MUST run as a single
# Uvicorn process (no --reload / --workers).
job_queue: "asyncio.Queue[str] | None" = None
book_jobs: Dict[str, BookJob] = {}
_worker_task: "asyncio.Task | None" = None


def _open_library(ws: store.Workspace) -> None:
    """Put one library in order after a restart."""
    where = f" in workspace {ws.id[:8]}" if ws.id else ""
    n = ws.reconcile_on_startup()
    if n:
        print(f"[startup] marked {n} interrupted book(s) as failed{where}", flush=True)
    adopted = ws.adopt_orphan_files()
    if adopted:
        print(f"[startup] adopted {adopted} pre-existing beat book(s) into library{where}", flush=True)
    grouped = ws.backfill_source_groups()
    if grouped:
        print(f"[startup] grouped {grouped} book(s) by the stories they were built from{where}", flush=True)
    flagged = _check_existing_books(ws)
    if flagged:
        print(f"[startup] {flagged} existing beat book(s) look damaged; they are marked in the library{where}",
              flush=True)


def current_workspace(conn: HTTPConnection) -> store.Workspace:
    """The library this request may use. Every route that reads or writes
    books takes it from here."""
    return getattr(conn.state, "workspace", None) or store.DEFAULT


def _working(ws: store.Workspace) -> bool:
    """Whether a book in this library is waiting or being worked on."""
    return any(j.workspace is ws and not j.done.is_set() for j in book_jobs.values())


def _check_room_for_a_job(ws: store.Workspace) -> None:
    demo.check(not _working(ws), "One of your books is still being worked on. Wait for it to finish.")
    demo.check(sum(not j.done.is_set() for j in book_jobs.values()) < demo.limit("MAX_QUEUE"),
               "The demo is busy: too many books are waiting. Try again in a while.")
    demo.embed_spend.check(ws.id)


def _forget_workspace(ws: store.Workspace) -> None:
    """Delete a visitor's library and everything held in memory for it."""
    for table in (book_jobs, sessions, ingest_jobs):
        for key in [k for k, v in table.items() if v.workspace is ws]:
            table.pop(key)
    store.delete_workspace(ws.id)


async def _sweep_forever() -> None:
    """Hourly: delete workspaces nobody has used for a while, and trim the caches."""
    while True:
        try:
            gone = [ws for ws in demo.expired_workspaces() if not _working(ws)]
            for ws in gone:
                _forget_workspace(ws)
            if gone:
                print(f"[demo] deleted {len(gone)} expired workspace(s)", flush=True)
            await asyncio.to_thread(embed_cache.trim)
            await asyncio.to_thread(page_fetcher.trim_cache)
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(3600)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    global job_queue, _worker_task
    demo.configure()
    if demo.enabled():
        # Model calls wait in threads. The default pool, sized to the machine's
        # few cores, would let one visitor's upload hold up everyone's work.
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=32))
    _open_library(store.DEFAULT)
    for ws in store.all_workspaces():
        _open_library(ws)
    log_model_settings()
    job_queue = asyncio.Queue()
    _worker_task = asyncio.create_task(generation_worker(job_queue, book_jobs))
    sweeper = asyncio.create_task(_sweep_forever()) if demo.enabled() else None
    print("[startup] generation worker started (single process — do not use "
          "--reload/--workers)", flush=True)
    try:
        yield
    finally:
        for task in (_worker_task, sweeper):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


app = FastAPI(title="Beat Book Builder", lifespan=lifespan)


app.add_middleware(demo.Gate)
app.include_router(demo.router)


@app.exception_handler(demo.LimitReached)
async def limit_reached(_request, exc: demo.LimitReached):
    return JSONResponse({"error": str(exc), "code": "limit"}, status_code=429)


@app.exception_handler(demo.KeyRequired)
async def key_required(_request, exc: demo.KeyRequired):
    return JSONResponse({"error": str(exc), "code": "key"}, status_code=401)

# Files in flight per /ingest request. Each long file also reads up to
# NORMALIZE_CONCURRENCY windows at once, so this bounds the Claude calls
# made against the account's per-minute limits.
_INGEST_CONCURRENCY = 4

@dataclass
class SessionData:
    pipeline_result: PipelineResult
    embed_model: Optional[str] = None
    workspace: store.Workspace = store.DEFAULT

# In-memory handoff between /process and POST /books: session_id → SessionData.
# Bounded so heavy corpora don't leak — once POST /books runs, the BookJob owns
# the corpus, so eviction here is safe.
_SESSIONS_CAP = 16
sessions: "OrderedDict[str, SessionData]" = OrderedDict()


def _remember_session(session_id: str, result: PipelineResult, embed_model: Optional[str] = None,
                      ws: store.Workspace = store.DEFAULT) -> None:
    sessions[session_id] = SessionData(pipeline_result=result, embed_model=embed_model, workspace=ws)
    sessions.move_to_end(session_id)
    while len(sessions) > _SESSIONS_CAP:
        sessions.popitem(last=False)


@dataclass
class IngestJob:
    job_id: str
    workspace: store.Workspace = store.DEFAULT
    msg_queue: queue.Queue = field(default_factory=queue.Queue)
    done: bool = False
    result: Optional[dict] = None
    error: str = ""


# Finished ones are kept for a browser that reconnects, up to a limit: each
# holds the text of the stories it found.
_INGEST_JOBS_CAP = 32
ingest_jobs: Dict[str, IngestJob] = {}


def _remember_ingest_job(job: IngestJob) -> None:
    ingest_jobs[job.job_id] = job
    for old in [k for k, j in ingest_jobs.items() if j.done][:max(0, len(ingest_jobs) - _INGEST_JOBS_CAP)]:
        ingest_jobs.pop(old)


class StoryIn(BaseModel):
    """Content entry payload accepted by /process. The pipeline only requires
    title + content; the rest are passed through if non-empty."""
    title: str
    content: str
    date: str = ""
    author: str = ""
    organization: str = ""
    language: str = ""
    link: str = ""
    content_type: str = "article"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ProcessRequest(BaseModel):
    stories: List[StoryIn] = Field(default_factory=list)
    embed_model: Optional[str] = None

# ─────────────────────────────────────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    # Never cached: the page names the script versions to load, so a reload
    # must always get the current one.
    return FileResponse("static/index.html", headers={"Cache-Control": "no-cache"})


def _frontend_version() -> str:
    """A fingerprint of the frontend files. An open tab compares it with the
    one it loaded, so it can tell the user to reload after an update (a
    single-page app keeps running its old scripts until it's reloaded)."""
    import hashlib
    h = hashlib.sha256()
    for f in sorted(Path("static").glob("*.*")):
        if f.suffix in (".js", ".css", ".html"):
            h.update(f.name.encode())
            h.update(str(f.stat().st_mtime_ns).encode())
    return h.hexdigest()[:12]


@app.get("/api/version")
async def frontend_version():
    return JSONResponse({"frontend": _frontend_version()}, headers={"Cache-Control": "no-store"})


@app.get("/api/embed-config")
async def embed_config():
    provider = get_embed_provider()
    result: dict = {"provider": provider}
    if provider == "ollama":
        try:
            result["models"] = list_ollama_models()
        except Exception:
            result["models"] = []
        result["default_model"] = os.environ.get("OLLAMA_EMBED_MODEL", DEFAULT_OLLAMA_EMBED_MODEL)
    else:
        model = (jina_embed_model() if provider == "jina"
                 else os.environ.get("OPENAI_EMBED_MODEL", "text-embedding-3-small"))
        result["models"] = [{"name": model}]
        result["default_model"] = model
    return JSONResponse(result)


@app.post("/api/check-key")
async def check_key(anthropic_key: str = Depends(demo.anthropic_key)):
    """Whether Anthropic accepts the visitor's key. Listing models is free."""
    import anthropic
    client = anthropic.Anthropic(api_key=anthropic_key, timeout=15.0, max_retries=1)
    try:
        await asyncio.to_thread(client.models.list, limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return JSONResponse({"error": "Anthropic did not accept that key. Check it and try again.",
                             "code": "key"}, status_code=401)
    except anthropic.AnthropicError as e:
        return JSONResponse({"error": f"Could not reach Anthropic to check the key ({type(e).__name__}). "
                                      "Try again in a minute."}, status_code=502)
    return JSONResponse({"ok": True})


@app.get("/api/egress-plan")
async def egress_plan_endpoint(web_research: bool = True):
    """What each stage sends off this machine, and where, under the current
    configuration. Shown on the create screen before generation starts;
    ?web_research=false leaves out the research step."""
    return JSONResponse(egress_summary(web_research))


async def _run_ingest_job(
    job: IngestJob,
    buffered_files: List[tuple[str, bytes]],
    url_list: List[str],
    *,
    anthropic_key: str,
    provider: Optional[ChatProvider] = None,
) -> None:
    loop = asyncio.get_event_loop()
    semaphore = asyncio.Semaphore(_INGEST_CONCURRENCY)
    total_sources = len(buffered_files) + len(url_list)

    job.msg_queue.put({"type": "job_started", "total_sources": total_sources})

    async def run_file(name: str, raw: bytes):
        async with semaphore:
            job.msg_queue.put({"type": "source_started", "source_label": name})

            def on_progress(payload: dict):
                job.msg_queue.put({
                    "type": "source_progress",
                    "source_label": name,
                    **payload,
                })

            result = await loop.run_in_executor(
                None,
                lambda: ingest_file(
                    name,
                    raw,
                    anthropic_key,
                    provider=provider,
                    on_progress=on_progress,
                ),
            )
            job.msg_queue.put({
                "type": "source_done",
                "source_label": name,
                "num_entries": len(result.stories),
                "excluded": result.excluded,
            })
            return result

    async def run_url(url: str):
        async with semaphore:
            job.msg_queue.put({"type": "source_started", "source_label": url})

            def on_progress(payload: dict):
                job.msg_queue.put({
                    "type": "source_progress",
                    "source_label": url,
                    **payload,
                })

            result = await loop.run_in_executor(
                None,
                lambda: ingest_url(
                    url,
                    anthropic_key,
                    provider=provider,
                    on_progress=on_progress,
                ),
            )
            job.msg_queue.put({
                "type": "source_done",
                "source_label": url,
                "num_entries": len(result.stories),
                "excluded": result.excluded,
            })
            return result

    async def alone(run, label: str, kind: str):
        """One source's failure excludes that source, not the whole upload."""
        try:
            return await run
        except Exception as e:
            import traceback
            traceback.print_exc()
            job.msg_queue.put({"type": "source_done", "source_label": label, "num_entries": 0, "excluded": True})
            return IngestedSource(source_label=label, kind=kind, excluded=True,
                                  extract_error=f"{type(e).__name__}: {e}",
                                  skip_reason=f"{label}: could not be processed ({type(e).__name__}).")

    tasks = [alone(run_file(name, raw), name, "file") for name, raw in buffered_files]
    tasks += [alone(run_url(u), u, "url") for u in url_list]

    try:
        results = await asyncio.gather(*tasks)
    except Exception as e:
        import traceback
        traceback.print_exc()
        job.error = f"Ingestion failed: {type(e).__name__}: {e}"
        job.msg_queue.put({"type": "error", "error": job.error})
        job.done = True
        return

    sources = [r.to_preview_dict() for r in results]
    total_stories = sum(len(r.stories) for r in results)
    job.result = {
        "sources": sources,
        "total_stories": total_stories,
        "total_sources": len(results),
    }
    job.msg_queue.put({"type": "done", **job.result})
    job.done = True


@app.post("/ingest/start")
async def ingest_start(
    files: List[UploadFile] = File(default_factory=list),
    urls: str = Form(""),
    ws: store.Workspace = Depends(current_workspace),
    anthropic_key: str = Depends(demo.anthropic_key),
):
    """Start ingest in the background and return a job id."""
    chat_provider_name = os.environ.get("CHAT_PROVIDER", "anthropic").strip().lower()
    if not anthropic_key and chat_provider_name == "anthropic":
        return JSONResponse(
            {"error": "ANTHROPIC_API_KEY not configured."}, status_code=500
        )
    ingest_provider = get_chat_provider(api_key=anthropic_key or None)

    url_list = [u.strip() for u in urls.splitlines() if u.strip()]

    if not files and not url_list:
        return JSONResponse(
            {"error": "No files or URLs provided."}, status_code=400
        )

    demo.check_upload(len(files), len(url_list))
    demo.check(not any(j.workspace is ws and not j.done for j in ingest_jobs.values()),
               "Your last upload is still being read. Wait for it to finish.")

    buffered_files: List[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        buffered_files.append((f.filename or "upload.bin", raw))

    job_id = str(uuid.uuid4())[:10]
    job = IngestJob(job_id=job_id, workspace=ws)
    _remember_ingest_job(job)

    asyncio.create_task(
        _run_ingest_job(
            job,
            buffered_files,
            url_list,
            anthropic_key=anthropic_key,
            provider=ingest_provider,
        )
    )

    return JSONResponse({"job_id": job_id})


@app.get("/ingest/stream/{job_id}")
async def ingest_stream(job_id: str, ws: store.Workspace = Depends(current_workspace)):
    job = ingest_jobs.get(job_id)
    if not job or job.workspace is not ws:
        return JSONResponse({"error": "Invalid ingest job."}, status_code=404)

    async def event_stream():
        while not job.done or not job.msg_queue.empty():
            try:
                msg = job.msg_queue.get_nowait()
                yield f"data: {json.dumps(msg)}\n\n"
            except queue.Empty:
                await asyncio.sleep(0.1)
        if job.error and job.result is None:
            yield f"data: {json.dumps({'type': 'error', 'error': job.error})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# The demo's analyses: whose are waiting or running, and the turn they take.
_analyzing: set = set()
_analysis_turn = asyncio.Lock()


@app.post("/process")
async def process(body: ProcessRequest, ws: store.Workspace = Depends(current_workspace),
                  anthropic_key: str = Depends(demo.anthropic_key)):
    """Run the embedding + clustering pipeline on a confirmed list of stories.
    Streams SSE progress events, terminates with a session_id the frontend can
    open over WebSocket for the agent conversation."""
    stories = [
        {k: v for k, v in s.model_dump().items() if v or k in ("title", "content")}
        for s in body.stories
    ]
    if not stories:
        return JSONResponse({"error": "No stories provided."}, status_code=400)

    demo.check_stories(stories)
    demo.embed_spend.check(ws.id)
    demo.check(ws.id not in _analyzing, "Your last set of stories is still being analyzed. Wait for it to finish.")

    try:
        embed_clt = get_embed_client(model_override=body.embed_model, on_tokens=demo.embed_meter(ws))
    except Exception as e:
        return JSONResponse({"error": f"Embedding provider not configured: {e}"}, status_code=500)
    try:
        chat_pvd = get_chat_provider(api_key=anthropic_key or None)
    except Exception as e:
        return JSONResponse({"error": f"Chat provider not configured: {e}"}, status_code=500)

    progress_queue: queue.Queue = queue.Queue()

    def on_progress(step: str, fraction: float, detail: str):
        progress_queue.put({"step": step, "fraction": fraction, "detail": detail})

    async def event_stream():
        loop = asyncio.get_event_loop()
        if demo.enabled():
            # Clustering keeps the processor busy, so visitors take turns.
            _analyzing.add(ws.id)
            try:
                while _analysis_turn.locked():
                    yield f"data: {json.dumps({'type': 'progress', 'step': 'waiting', 'fraction': 0, 'detail': 'Another visitor is ahead of you'})}\n\n"
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(_analysis_turn.acquire(), timeout=5)
                        break
                else:
                    await _analysis_turn.acquire()
            except BaseException:
                _analyzing.discard(ws.id)
                raise
        future = loop.run_in_executor(
            None, run_pipeline, stories, embed_clt, chat_pvd, on_progress
        )
        if demo.enabled():
            # When the work ends, not when the browser goes away.
            def _done(_future):
                _analyzing.discard(ws.id)
                _analysis_turn.release()
            future.add_done_callback(_done)

        last_sent = loop.time()
        while not future.done():
            try:
                msg = progress_queue.get_nowait()
                yield f"data: {json.dumps({'type': 'progress', **msg})}\n\n"
                last_sent = loop.time()
            except queue.Empty:
                # A slow embedding/labeling call (e.g. a local CPU-bound
                # Ollama model) can leave the queue empty for a long stretch.
                # Without some bytes flowing, GitHub Codespaces' port-forward
                # proxy (and many reverse proxies) will reset an idle-looking
                # connection, which the browser surfaces as an opaque stream
                # error rather than a clean HTTP status. An SSE comment line
                # is invisible to the frontend's event parser but keeps the
                # connection demonstrably alive.
                if loop.time() - last_sent > 10:
                    yield ": heartbeat\n\n"
                    last_sent = loop.time()
            await asyncio.sleep(0.15)

        while not progress_queue.empty():
            msg = progress_queue.get_nowait()
            yield f"data: {json.dumps({'type': 'progress', **msg})}\n\n"

        try:
            result = future.result()
        except Exception as e:
            import traceback
            traceback.print_exc()
            yield f"data: {json.dumps({'type': 'error', 'error': f'{type(e).__name__}: {e}'})}\n\n"
            return

        session_id = str(uuid.uuid4())[:8]
        _remember_session(session_id, result, embed_model=body.embed_model, ws=ws)

        yield (
            "data: " + json.dumps({
                "type": "done",
                "session_id": session_id,
                "num_stories": len(stories),
                "num_topics": len(result.topics),
                "broad_topics": {k: len(v) for k, v in result.broad_topics.items()},
                "specific_topics": {k: len(v) for k, v in result.specific_topics.items()},
            }) + "\n\n"
        )

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ─────────────────────────────────────────────────────────────────────────────
# BOOKS — library index + background generation
# ─────────────────────────────────────────────────────────────────────────────

def _prettify_stem(stem: str) -> str:
    """Human title from a stem (de-underscore, drop the _beat_book suffix)."""
    s = stem.replace("_beat_book", "").replace("_", " ").replace("-", " ").strip()
    s = re.sub(r"\s+", " ", s)
    return s.title() if s else "Beat Book"


# ─────────────────────────────────────────────────────────────────────────────
# WORD (.docx) EXPORT
# ─────────────────────────────────────────────────────────────────────────────
# Convert the canonical beat-book Markdown to a .docx on demand. Handles the
# elements the writing agent actually emits: headings, paragraphs, bullet/
# numbered lists, blockquotes, and inline bold/italic/links. Markdown tables
# become plain pipe-joined lines (beat books are overwhelmingly prose).

# One regex over the inline span types, matched left-to-right.
_INLINE_MD_RE = re.compile(
    r"(\[([^\]]+)\]\((https?://[^)\s]+)\))"   # 1 link, 2 text, 3 url
    r"|(\*\*(.+?)\*\*)"                        # 4/5 bold  **x**
    r"|(__(.+?)__)"                            # 6/7 bold  __x__
    r"|(\*(.+?)\*)"                            # 8/9 italic *x*
    r"|(?<!\w)(_(.+?)_)(?!\w)"                 # 10/11 italic _x_ (word-boundary)
)


def _docx_add_hyperlink(paragraph, text: str, url: str) -> None:
    """Append a real clickable hyperlink run to a python-docx paragraph."""
    from docx.oxml.shared import OxmlElement, qn
    part = paragraph.part
    r_id = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")
    color = OxmlElement("w:color"); color.set(qn("w:val"), "0563C1"); rPr.append(color)
    underline = OxmlElement("w:u"); underline.set(qn("w:val"), "single"); rPr.append(underline)
    run.append(rPr)
    t = OxmlElement("w:t"); t.text = text; run.append(t)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def _docx_add_inline(paragraph, text: str) -> None:
    """Add text to a paragraph, rendering inline **bold**, *italic*, and links."""
    pos = 0
    for m in _INLINE_MD_RE.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos:m.start()])
        if m.group(1):                          # link
            _docx_add_hyperlink(paragraph, m.group(2), m.group(3))
        elif m.group(4) or m.group(6):          # bold
            paragraph.add_run(m.group(5) or m.group(7)).bold = True
        elif m.group(8) or m.group(10):         # italic
            paragraph.add_run(m.group(9) or m.group(11)).italic = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def _citation_source_key(passage: Dict[str, Any]) -> str:
    return f"{passage.get('article_id')}::{passage.get('passage_offset', 'x')}::{passage.get('passage_length', 'x')}"


def _citation_numbering(entries: List[Dict[str, Any]]) -> tuple[Dict[int, int], "OrderedDict[str, Dict[str, Any]]"]:
    """Mirror static/reader.js's citation pipeline (Pass 1-3): pick each
    sentence's best (first) support, collapse consecutive runs that cite the
    same passage down to one visible marker, and assign sequential numbers.
    Returns (number_by_entry_index, sources_by_key) with sources in first-seen
    order, matching what the web Reader's footnote panel shows."""
    primary_by_idx: List[Optional[Dict[str, Any]]] = []
    for entry in entries:
        content = entry.get("content", "")
        # Older books never cited table rows; their rows have no `kind`.
        if content.lstrip().startswith("|") and entry.get("kind") != "table_row":
            primary_by_idx.append(None)
            continue
        primary = None
        if not entry.get("passthrough") and entry.get("supports"):
            primary = entry["supports"][0]
        primary_by_idx.append(primary)

    show_cite_at: set = set()
    run_key: Optional[str] = None
    run_last_idx = -1

    def flush():
        nonlocal run_key, run_last_idx
        if run_last_idx >= 0:
            show_cite_at.add(run_last_idx)
        run_key = None
        run_last_idx = -1

    for i, primary in enumerate(primary_by_idx):
        if primary:
            key = _citation_source_key(primary)
            if run_key is not None and key != run_key:
                flush()
            run_key = key
            run_last_idx = i
        elif entries[i].get("content", "").strip():
            flush()
    flush()

    number_by_idx: Dict[int, int] = {}
    sources_by_key: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    next_number = 1
    for i in sorted(show_cite_at):
        primary = primary_by_idx[i]
        key = _citation_source_key(primary)
        number_by_idx[i] = next_number
        next_number += 1
        bucket = sources_by_key.setdefault(key, {"primary": primary, "numbers": []})
        bucket["numbers"].append(number_by_idx[i])

    return number_by_idx, sources_by_key


def _docx_add_citation_marker(paragraph, number: int) -> None:
    run = paragraph.add_run(str(number))
    run.font.superscript = True


def _docx_add_sources_section(doc, sources_by_key: Dict[str, Dict[str, Any]]) -> None:
    if not sources_by_key:
        return
    doc.add_heading("Sources", level=1)
    for info in sources_by_key.values():
        primary = info["primary"]
        label = ", ".join(str(n) for n in info["numbers"])
        title = primary.get("article_title") or "Untitled"
        meta_bits = [b for b in (primary.get("article_author"), primary.get("article_date")) if b]
        meta = f" ({', '.join(meta_bits)})" if meta_bits else ""
        p = doc.add_paragraph(style="List Number")
        p.add_run(f"[{label}] ").bold = True
        p.add_run(f"{title}{meta}")
        if primary.get("passage_text"):
            doc.add_paragraph(primary["passage_text"], style="Intense Quote")


def _docx_add_sourcing_section(doc, entries: List[Dict[str, Any]], stats: Dict[str, Any]) -> None:
    """"About the sourcing": the book's counts, why some facts have no
    source, and each unsourced factual claim with its reason. A printed or
    shared copy can't show the reader's hover notes, so it says it here."""
    from beatbook.citations.claim_evidence import UNSOURCED_REASONS
    claims = [e for e in entries if not e.get("passthrough")]
    if not claims:
        return
    unsourced = [e for e in claims if e.get("provenance") == "unsupported"]
    count = lambda prov: sum(1 for e in claims if e.get("provenance") == prov)
    doc.add_heading("About the sourcing", level=1)
    doc.add_paragraph(
        f"{count('corpus')} of {len(claims)} claims match a passage in the stories this book was "
        f"built from; the superscript numbers point to them. {count('web')} were added from web "
        f"pages and quote those pages. {count('analysis')} are analysis or interpretation, which no "
        f"record could confirm. {count('guidance')} are tips and story ideas. {len(unsourced)} "
        "factual claims have no matching source.")
    if not unsourced:
        return
    doc.add_paragraph(
        "Why some facts have no source: the writing model drafted this book from the stories, and "
        "along the way it sometimes joins details from different stories, rewords them, or adds "
        "background from its own training, which isn't tied to any source. Treat the claims below "
        "as leads to verify, not as reported facts.")
    reasons = stats.get("unsourced_reasons") or {}
    if reasons:
        bits = []
        if reasons.get("outside_stories"):
            bits.append(f"{reasons['outside_stories']} mention details found in none of the stories")
        if reasons.get("in_stories"):
            bits.append(f"{reasons['in_stories']} use details from the stories that no single passage states together")
        if reasons.get("contradicted"):
            n = reasons["contradicted"]
            bits.append(f"{n} {'is' if n == 1 else 'are'} contradicted by a story")
        if reasons.get("outcome_not_stated"):
            bits.append(f"{reasons['outcome_not_stated']} state an outcome that no matching passage reports")
        if reasons.get("no_details"):
            bits.append(f"{reasons['no_details']} name nothing specific to look up")
        doc.add_paragraph("Of these, " + "; ".join(bits) + ".")
    doc.add_heading("Claims to check", level=2)
    for e in unsourced:
        p = doc.add_paragraph(style="List Bullet")
        _docx_add_inline(p, re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", e.get("content", "")).strip())
        why = UNSOURCED_REASONS.get(e.get("unsourced_reason", ""), "No passage in the stories matches it.")
        missing = e.get("details_not_in_stories") or []
        note = why.replace("your stories", "the stories") + (f" Not in any story: {', '.join(missing)}." if missing else "")
        if e.get("unsourced_reason") == "contradicted" and e.get("contradicted_by"):
            c = e["contradicted_by"]
            where = ", ".join(x for x in (c.get("article_title"), c.get("article_date")) if x)
            note = f"Contradicted by the stories. {where + ': ' if where else ''}“{c.get('sentence', '')}”"
        if e.get("unsourced_reason") == "outcome_not_stated" and e.get("outcome_not_stated"):
            note += " Outcome it states: " + ", ".join(f"“{w}”" for w in e["outcome_not_stated"]) + "."
        run = p.add_run(f" — {note}")
        run.italic = True


def _markdown_to_docx(markdown_text: str, entries: Optional[List[Dict[str, Any]]] = None,
                      stats: Optional[Dict[str, Any]] = None) -> bytes:
    """Render beat-book Markdown to .docx bytes. When `entries` (the
    citation-matcher's per-sentence entry list, from `{stem}.json`) is given,
    cited sentences get a superscript marker and a "Sources" section is
    appended — mirroring the web Reader's footnotes. Without it, renders the
    same as plain Markdown-to-docx always has."""
    from docx import Document

    if entries is None:
        entries = [{"content": line, "passthrough": True, "supports": []}
                   for line in markdown_text.split("\n")]

    number_by_idx, sources_by_key = _citation_numbering(entries)

    doc = Document()
    in_code = False
    current_p = None   # open paragraph accumulating consecutive prose sentences

    for i, entry in enumerate(entries):
        line = entry.get("content", "").rstrip()
        stripped = line.strip()
        is_passthrough = entry.get("passthrough", True)
        marker = number_by_idx.get(i)

        # Cited bullets and table rows are non-passthrough but must still
        # render as bullets and rows, with the marker at the end.
        if not is_passthrough and entry.get("kind", "sentence") == "sentence":
            if current_p is None:
                current_p = doc.add_paragraph()
            else:
                current_p.add_run(" ")
            _docx_add_inline(current_p, stripped)
            if i in number_by_idx:
                _docx_add_citation_marker(current_p, number_by_idx[i])
            continue

        current_p = None   # any passthrough line ends the open prose paragraph

        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            doc.add_paragraph(line, style="No Spacing")
            continue
        if not stripped:
            continue
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):   # horizontal rule
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            level = min(len(heading.group(1)), 4)
            p = doc.add_heading(level=level)
            _docx_add_inline(p, heading.group(2))
            continue

        if stripped.startswith(">"):
            p = doc.add_paragraph(style="Intense Quote")
            _docx_add_inline(p, stripped.lstrip("> ").rstrip())
            continue

        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        if bullet:
            p = doc.add_paragraph(style="List Bullet")
            _docx_add_inline(p, bullet.group(1))
            if marker:
                _docx_add_citation_marker(p, marker)
            continue

        numbered = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if numbered:
            p = doc.add_paragraph(style="List Number")
            _docx_add_inline(p, numbered.group(1))
            if marker:
                _docx_add_citation_marker(p, marker)
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                continue   # table separator row
            p = doc.add_paragraph()
            _docx_add_inline(p, "  |  ".join(cells))
            if marker:
                _docx_add_citation_marker(p, marker)
            continue

        p = doc.add_paragraph()
        _docx_add_inline(p, stripped)

    if stats is not None:
        _docx_add_sourcing_section(doc, entries, stats)
    _docx_add_sources_section(doc, sources_by_key)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


VALID_STYLES = ("narrative", "scannable", "briefing")


class CreateBookRequest(BaseModel):
    session_id: str
    selected_topics: List[str] = Field(default_factory=list)
    title: Optional[str] = None
    style: str = "narrative"
    length: str = "standard"        # brief | standard | indepth (see LENGTH_PRESETS)
    web_research: bool = True       # add checked facts from the web (Claude)
    custom_instructions: str = ""   # the reporter's own direction for the book (see custom_instructions.py)
    folder_id: Optional[str] = None  # file the book here; None files it with earlier builds of these stories


class UpdateBookRequest(BaseModel):
    kind: str                                        # "stories" | "research" (see update_job.UPDATE_KINDS)
    stories: List[StoryIn] = Field(default_factory=list)   # for kind "stories": the stories to add


class PatchBookRequest(BaseModel):
    title: Optional[str] = None
    opened: Optional[bool] = None
    folder_id: Optional[str] = None   # send null to unfile; leave out to keep


class FolderRequest(BaseModel):
    name: str = ""


@app.get("/books")
async def list_books_endpoint(ws: store.Workspace = Depends(current_workspace)):
    books = ws.list_books()
    for b in books:
        j = book_jobs.get(b["id"])
        b["is_active"] = bool(j and not j.done.is_set())
    return JSONResponse(books)


@app.get("/books/{book_id}")
async def get_book_endpoint(book_id: str, ws: store.Workspace = Depends(current_workspace)):
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    return JSONResponse(rec)


# Files a book's reader may load, by name. Everything else under output/
# (other books' files, library.json, research sandboxes) stays unserved.
_BOOK_FILES = {
    "markdown": (".md", "text/markdown; charset=utf-8"),
    "draft": (".draft.md", "text/markdown; charset=utf-8"),
    "untrimmed": (".untrimmed.md", "text/markdown; charset=utf-8"),
    "entries": (".json", "application/json"),
    "sources": ("_sources.json", "application/json"),
    "manifest": (".manifest.json", "application/json"),
}
BOOK_FILE_SUFFIXES = tuple(v[0] for v in _BOOK_FILES.values())


@app.get("/books/{book_id}/files/{kind}")
async def get_book_file(book_id: str, kind: str, ws: store.Workspace = Depends(current_workspace)):
    """Serve one of a book's output files by book id. Replaces the old static
    mount of the whole output/ directory, which let any client that could
    reach the server list-guess stems and read full source text, library.json,
    and the research agent's sandbox. Outside the hosted demo (demo.py) the app
    has no authentication, so keep it bound to 127.0.0.1."""
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    spec = _BOOK_FILES.get(kind)
    if spec is None:
        return JSONResponse({"error": f"Unknown file '{kind}'."}, status_code=404)
    path = ws.output_dir / f"{rec['stem']}{spec[0]}"
    if not path.is_file():
        return JSONResponse({"error": "Not available for this beat book."}, status_code=404)
    return FileResponse(path, media_type=spec[1], headers={"Cache-Control": "no-store"})


@app.get("/books/{book_id}/versions")
async def list_book_versions(book_id: str, ws: store.Workspace = Depends(current_workspace)):
    """The earlier versions saved by updates, oldest first, plus the current
    one. Version ``version`` is the file set the reader shows now."""
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    return JSONResponse({
        "current": int(rec.get("version") or 1),
        "versions": rec.get("versions") or [],
    })


@app.get("/books/{book_id}/versions/{n}/files/{kind}")
async def get_book_version_file(book_id: str, n: int, kind: str, ws: store.Workspace = Depends(current_workspace)):
    """One file of an earlier version, by the same names as ``/files/{kind}``."""
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    spec = _BOOK_FILES.get(kind)
    if spec is None:
        return JSONResponse({"error": f"Unknown file '{kind}'."}, status_code=404)
    if n not in {v.get("n") for v in (rec.get("versions") or [])}:
        return JSONResponse({"error": "No such version."}, status_code=404)
    path = ws.version_dir(rec["stem"], n) / f"{rec['stem']}{spec[0]}"
    if not path.is_file():
        return JSONResponse({"error": "Not available for this version."}, status_code=404)
    return FileResponse(path, media_type=spec[1], headers={"Cache-Control": "no-store"})


@app.get("/books/{book_id}/docx")
async def download_book_docx(book_id: str, ws: store.Workspace = Depends(current_workspace)):
    """Convert the canonical beat-book Markdown to a Word document on demand."""
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    stem = rec.get("stem", "")
    md_path = ws.output_dir / f"{stem}.md"
    if not md_path.exists():
        return JSONResponse(
            {"error": "This beat book isn't ready to download yet."}, status_code=409)
    entries = None
    stats = None
    citations_path = ws.output_dir / f"{stem}.json"
    if citations_path.exists():
        try:
            payload = json.loads(citations_path.read_text(encoding="utf-8"))
            entries, stats = payload.get("entries"), payload.get("stats") or {}
        except Exception:
            entries, stats = None, None
    try:
        data = _markdown_to_docx(md_path.read_text(encoding="utf-8"), entries, stats)
    except Exception as e:
        return JSONResponse(
            {"error": f"Could not build the Word document: {type(e).__name__}: {e}"},
            status_code=500)
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{stem}.docx"'},
    )


@app.post("/books")
async def create_book_endpoint(body: CreateBookRequest, ws: store.Workspace = Depends(current_workspace),
                               anthropic_key: str = Depends(demo.anthropic_key)):
    """Enqueue a beat book for background generation. Returns immediately with a
    book_id; progress streams over WS /ws/books/{book_id}."""
    sess = sessions.get(body.session_id)
    if sess is None or sess.workspace is not ws:
        return JSONResponse(
            {"error": "Invalid or expired session. Please re-run the pipeline."},
            status_code=404,
        )
    pr = sess.pipeline_result
    style = body.style if body.style in VALID_STYLES else "narrative"
    target_words = LENGTH_PRESETS.get(body.length, DEFAULT_TARGET_WORDS)
    try:
        instructions = custom_instructions.clean(body.custom_instructions)
    except custom_instructions.InstructionsTooLong as e:
        return JSONResponse({"error": str(e)}, status_code=400)

    valid = set(pr.topics.keys())
    selected = [t for t in body.selected_topics if t in valid]
    if not selected:
        selected = list(pr.topics.keys())

    desired = _derive_filename(pr)
    if desired.endswith(".md"):
        desired = desired[:-3]
    provisional_title = (body.title or "").strip() or _prettify_stem(desired)

    _check_room_for_a_job(ws)
    demo.check(sum(b.get("status") != "failed" for b in ws.list_books()) < demo.limit("MAX_BOOKS"),
               f"This demo keeps up to {demo.limit('MAX_BOOKS')} books. Delete one to make another.")

    rec = ws.create_book(
        title=provisional_title,
        desired_stem=desired,
        num_stories=len(pr.stories),
        num_topics=len(selected),
        selected_topics=selected,
        style=style,
        custom_instructions=instructions,
        source_keys=source_groups.fingerprint(pr.stories),
        folder_id=body.folder_id,
    )

    job = BookJob(book_id=rec["id"], workspace=ws, anthropic_key=anthropic_key,
                  pipeline_result=pr, selected_topics=selected, style=style,
                  target_words=target_words, embed_model=sess.embed_model, web_research=body.web_research,
                  custom_instructions=instructions)
    book_jobs[rec["id"]] = job
    if job_queue is not None:
        await job_queue.put(rec["id"])

    return JSONResponse({"book_id": rec["id"], "stem": rec["stem"], "status": "queued"})


@app.post("/books/{book_id}/updates")
async def update_book_endpoint(book_id: str, body: UpdateBookRequest,
                               ws: store.Workspace = Depends(current_workspace),
                               anthropic_key: str = Depends(demo.anthropic_key)):
    """Enqueue an update to a finished book: add stories to it, or rerun web
    research on it. Returns at once; progress streams over WS /ws/books/{id}.
    The book stays readable, and unchanged, until the update has succeeded."""
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    if body.kind not in UPDATE_KINDS:
        return JSONResponse({"error": f"Unknown update '{body.kind}'. Use one of: {', '.join(UPDATE_KINDS)}."},
                            status_code=400)
    if rec.get("status") != "ready":
        return JSONResponse({"error": f"This beat book is {rec.get('status')}; wait for that to finish."},
                            status_code=409)
    old = book_jobs.get(book_id)
    if old is not None and not old.done.is_set():
        return JSONResponse({"error": "This beat book is still being worked on."}, status_code=409)
    stories = [
        {k: v for k, v in s.model_dump().items() if v or k in ("title", "content")}
        for s in body.stories
    ]
    if body.kind == "stories" and not stories:
        return JSONResponse({"error": "No stories provided."}, status_code=400)
    stem = rec.get("stem", "")
    if not (ws.output_dir / f"{stem}_sources.json").is_file() or not (ws.output_dir / f"{stem}.md").is_file():
        return JSONResponse(
            {"error": "This beat book's stories weren't saved, so it can't be updated. Build it again to update it."},
            status_code=409)

    _check_room_for_a_job(ws)
    if body.kind == "stories":
        demo.check_stories(stories, already=int(rec.get("num_stories") or 0))

    ws.update_book(book_id, status="updating", update_error="")
    job = BookJob(book_id=book_id, workspace=ws, anthropic_key=anthropic_key,
                  kind=body.kind, new_stories=stories if body.kind == "stories" else None,
                  style=rec.get("style") or "narrative", status="updating")
    book_jobs[book_id] = job
    if job_queue is not None:
        await job_queue.put(book_id)
    return JSONResponse({"book_id": book_id, "kind": body.kind, "status": "updating"})


@app.patch("/books/{book_id}")
async def patch_book_endpoint(book_id: str, body: PatchBookRequest, ws: store.Workspace = Depends(current_workspace)):
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    if body.title is not None:
        ws.update_book(book_id, title=body.title.strip() or rec["title"])
    if body.opened:
        ws.mark_opened(book_id)
    if "folder_id" in body.model_fields_set:
        try:
            ws.move_book(book_id, body.folder_id)
        except store.FolderError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse(ws.get_book(book_id))


@app.delete("/api/workspace")
async def delete_workspace_endpoint(ws: store.Workspace = Depends(current_workspace)):
    """The demo's "delete my books now". There is nothing like it locally."""
    if not demo.enabled() or ws is store.DEFAULT:
        return JSONResponse({"error": "Not found."}, status_code=404)
    if _working(ws) or ws.id in _analyzing:
        return JSONResponse({"error": "Something is still being worked on. Wait for it to finish."}, status_code=409)
    _forget_workspace(ws)
    response = JSONResponse({"ok": True})
    response.delete_cookie(demo.COOKIE)
    return response


# ── Folders ──────────────────────────────────────────────────────────────────

@app.get("/folders")
async def list_folders_endpoint(ws: store.Workspace = Depends(current_workspace)):
    return JSONResponse(ws.list_folders())


@app.post("/folders")
async def create_folder_endpoint(body: FolderRequest, ws: store.Workspace = Depends(current_workspace)):
    try:
        return JSONResponse(ws.create_folder(body.name))
    except store.FolderError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.patch("/folders/{folder_id}")
async def rename_folder_endpoint(folder_id: str, body: FolderRequest, ws: store.Workspace = Depends(current_workspace)):
    try:
        folder = ws.rename_folder(folder_id, body.name)
    except store.FolderError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    if folder is None:
        return JSONResponse({"error": "Folder not found."}, status_code=404)
    return JSONResponse(folder)


@app.delete("/folders/{folder_id}")
async def delete_folder_endpoint(folder_id: str, ws: store.Workspace = Depends(current_workspace)):
    """Remove a folder. Its books are kept and become unfiled."""
    moved = ws.delete_folder(folder_id)
    if moved is None:
        return JSONResponse({"error": "Folder not found."}, status_code=404)
    return JSONResponse({"ok": True, "books_unfiled": moved})


@app.delete("/books/{book_id}")
async def delete_book_endpoint(book_id: str, ws: store.Workspace = Depends(current_workspace)):
    rec = ws.get_book(book_id)
    if not rec:
        return JSONResponse({"error": "Beat book not found."}, status_code=404)
    job = book_jobs.get(book_id)
    if rec.get("status") in ("generating", "updating") and job and not job.done.is_set():
        return JSONResponse(
            {"error": f"Cannot delete a beat book while it is {rec['status']}."},
            status_code=409,
        )
    removed = ws.delete_book(book_id)
    if removed:
        stem = removed.get("stem", "")
        for suffix in BOOK_FILE_SUFFIXES:
            try:
                (ws.output_dir / f"{stem}{suffix}").unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(ws.sandbox_root / book_id, ignore_errors=True)
        ws.delete_versions(stem)
    book_jobs.pop(book_id, None)
    return JSONResponse({"ok": True})


@app.websocket("/ws/books/{book_id}")
async def book_ws(sock: WebSocket, book_id: str, ws: store.Workspace = Depends(current_workspace)):
    """Reconnectable progress for a generating book. On connect: status snapshot
    + replayed buffer, then live events. Falls back to the durable store record
    when no live job exists (e.g. refresh after the job finished, or a restart)."""
    await sock.accept()
    job = book_jobs.get(book_id)

    if job is not None and job.workspace is ws:
        sub: asyncio.Queue = asyncio.Queue(maxsize=1000)
        # Snapshot the buffer AND register under the same lock so the live
        # stream picks up exactly where the replay ends — no gap, no dupe.
        async with job.lock:
            snapshot = list(job.events)
            job.subscribers.add(sub)
        try:
            await sock.send_json({"type": "status", "status": job.status})
            if (ahead := jobs_ahead(book_jobs, job)):
                await sock.send_json({"type": "queue_position", "ahead": ahead})
            for ev in snapshot:
                await sock.send_json(ev)
            while not (job.done.is_set() and sub.empty()):
                try:
                    ev = await asyncio.wait_for(sub.get(), timeout=1.0)
                    await sock.send_json(ev)
                except asyncio.TimeoutError:
                    continue
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            async with job.lock:
                job.subscribers.discard(sub)
        with contextlib.suppress(Exception):
            await sock.close()
        return

    # No live job — synthesize a terminal message from the durable record.
    rec = ws.get_book(book_id)
    if not rec:
        with contextlib.suppress(Exception):
            await sock.send_json({"type": "error", "text": "Unknown beat book."})
            await sock.close()
        return
    with contextlib.suppress(Exception):
        await sock.send_json({"type": "status", "status": rec["status"]})
        if rec["status"] == "ready":
            stem = rec["stem"]
            filename = f"{stem}.md"
            await sock.send_json({
                "type": "beat_book",
                "filename": filename,
                "markdown_path": f"/books/{quote(book_id)}/files/markdown",
                "stem": stem,
            })
        elif rec["status"] == "failed":
            await sock.send_json({"type": "error", "text": rec.get("error") or "Generation failed."})
        await sock.close()


# ─────────────────────────────────────────────────────────────────────────────
# STATIC FILES (must be last so it doesn't shadow routes)
# ─────────────────────────────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory="static"), name="static")
