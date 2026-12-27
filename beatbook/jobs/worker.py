"""
worker.py
-------
Server-side beat-book generation, decoupled from any browser tab.

A single background worker pulls one book at a time off an asyncio queue and
runs it (``build_job.run_generation`` or ``update_job.run_update``),
driven by an ``emit(event)`` callback that buffers and broadcasts progress —
so generation is decoupled from any one browser tab.

``emit`` does two things under one lock: appends the event to a per-job replay
buffer AND fans it out to every connected subscriber queue. A tab that connects
(or reconnects after a refresh) gets the buffered events replayed, then the live
stream — with no gap or duplicate at the boundary because the WS handler's
"snapshot the buffer + register my queue" happens under the same lock.

CRITICAL: ``emit`` is async and must only be awaited on the event loop. Progress
that originates in executor threads (the citation matcher) is funnelled through a
plain ``queue.Queue`` that the loop drains and re-emits — never call ``emit``
from a worker thread.
"""

from __future__ import annotations

import asyncio
import itertools
import traceback
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional

from beatbook import demo
from beatbook.library import store
from beatbook.providers.embed_client import get_embed_client
from beatbook.providers.chat_provider import get_chat_provider
from beatbook.jobs.build_job import run_generation
from beatbook.jobs.update_job import run_update


# Heartbeats are keepalives — broadcast them but never buffer (meaningless and
# noisy on replay). The buffer is capped so a long run can't grow unbounded; the
# terminal event is also kept in ``final_event`` so a late joiner always learns
# the outcome even if buffer trimming ever reached it.
_NO_BUFFER_TYPES = {"heartbeat", "queue_position"}


_MAX_BUFFER = 4000
_job_order = itertools.count()


@dataclass
class BookJob:
    book_id: str
    workspace: store.Workspace = store.DEFAULT   # the library the book is in
    # Whose key pays for the job. Dropped when it ends; repr=False keeps it out of tracebacks.
    anthropic_key: str = field(default="", repr=False)
    pipeline_result: Any = None              # PipelineResult; nulled after run
    selected_topics: List[str] = field(default_factory=list)
    style: str = "narrative"
    target_words: int = 2000
    custom_instructions: str = ""            # the reporter's own direction, already cleaned
    embed_model: Optional[str] = None
    web_research: bool = True
    # "build" makes a new book. "stories" and "research" update an existing
    # one (see run_update); only "stories" carries new_stories.
    kind: str = "build"
    new_stories: Optional[List[dict]] = None
    status: str = "queued"
    order: int = field(default_factory=lambda: next(_job_order))
    events: List[dict] = field(default_factory=list)
    subscribers: set = field(default_factory=set)        # set[asyncio.Queue]
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    final_event: Optional[dict] = None


def make_emit(job: BookJob) -> Callable[[dict], Awaitable[None]]:
    """Build the ``emit(event)`` coroutine bound to one job: buffer + broadcast
    under the job lock."""

    async def emit(event: dict) -> None:
        async with job.lock:
            etype = event.get("type")
            if etype not in _NO_BUFFER_TYPES:
                job.events.append(event)
                if len(job.events) > _MAX_BUFFER:
                    job.events = job.events[-_MAX_BUFFER:]
            if etype in ("beat_book", "error"):
                job.final_event = event
            dead = []
            for q in job.subscribers:
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    dead.append(q)  # slow/stalled client — drop; it can reconnect
            for q in dead:
                job.subscribers.discard(q)

    return emit


def jobs_ahead(book_jobs: dict, job: BookJob) -> int:
    """How many books will be worked on, or finished, before this one starts."""
    return sum(j.order < job.order and not j.done.is_set() for j in book_jobs.values())


async def _tell_the_queue(book_jobs: dict) -> None:
    for j in list(book_jobs.values()):
        if not j.done.is_set() and j.subscribers and (ahead := jobs_ahead(book_jobs, j)):
            await make_emit(j)({"type": "queue_position", "ahead": ahead})


async def generation_worker(job_queue: asyncio.Queue, book_jobs: dict) -> None:
    """Single consumer: process one book at a time, forever. One worker makes
    'one generation at a time' structural — no extra mutex needed."""
    print("[jobs] generation worker running", flush=True)
    while True:
        book_id = await job_queue.get()
        try:
            job = book_jobs.get(book_id)
            if job is None:
                continue
            await _tell_the_queue(book_jobs)
            emit = make_emit(job)
            updating = job.kind != "build"
            job.status = "updating" if updating else "generating"
            anthropic_key, job.anthropic_key = job.anthropic_key, ""
            if updating:
                try:
                    await run_update(
                        book_id, job.kind, job.new_stories, emit, anthropic_key,
                        lambda model: get_embed_client(model_override=model, on_tokens=demo.embed_meter(job.workspace)),
                        ws=job.workspace)
                except Exception:
                    # run_update handles its own errors; a backstop, as below.
                    traceback.print_exc()
                    job.workspace.update_book(book_id, status="ready", update_error="internal error")
                    try:
                        await emit({"type": "error", "text": "Internal error during the update.", "update": True})
                    except Exception:
                        pass
                finally:
                    rec = job.workspace.get_book(book_id)
                    job.status = rec.get("status", "failed") if rec else "failed"
                    job.new_stories = None
                    job.done.set()
                continue
            try:
                embed_clt = get_embed_client(model_override=job.embed_model, on_tokens=demo.embed_meter(job.workspace))
            except Exception:
                # Missing key, unreachable Ollama host, bad model name, etc.
                # Citation matching is best-effort — the beat book is still
                # usable without it (see run_generation's embed_client=None
                # branch) — but a live exception here must never escape and
                # kill the single-consumer worker loop.
                traceback.print_exc()
                embed_clt = None
            chat_pvd = get_chat_provider(api_key=anthropic_key)
            try:
                await run_generation(
                    book_id, job.pipeline_result, job.selected_topics,
                    emit, anthropic_key, embed_clt,
                    style=job.style,
                    target_words=job.target_words,
                    custom_instructions=job.custom_instructions,
                    chat_provider=chat_pvd,
                    web_research=job.web_research,
                    ws=job.workspace,
                )
            except Exception:
                # run_generation already handles its own errors; this is a backstop
                # so one bad job can never kill the worker.
                traceback.print_exc()
                job.workspace.update_book(book_id, status="failed", error="internal error")
                try:
                    await emit({"type": "error", "text": "Internal error during generation."})
                except Exception:
                    pass
            finally:
                rec = job.workspace.get_book(book_id)
                job.status = rec.get("status", "failed") if rec else "failed"
                job.pipeline_result = None  # free the corpus; outputs are on disk now
                job.done.set()
        finally:
            job_queue.task_done()
