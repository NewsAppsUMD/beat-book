"""
jobs.py
-------
Server-side beat-book generation, decoupled from any browser tab.

A single background worker pulls one book at a time off an asyncio queue and
runs the full generation pipeline (agent draft ∥ research, then citations),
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
import difflib
import json
import os
import queue as _queue
import re
import time
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import quote

import book_loader
import model_caps
import store
import update
from agent import _final_max_tokens, revise_target_words, run_agent
from research_agent import run_research_agent
from citation_matcher import (
    _claim_key,
    _segment_markdown,
    claims_in_markdown,
    embed_source_stories,
    markdown_to_beatbook_entries,
    build_sources_file,
)
from embed_client import get_embed_client, get_embed_provider
from chat_provider import ChatProvider, get_chat_provider
from egress import egress_summary
from idea_check import check_story_ideas
from claim_evidence import (add_anchor_evidence, add_near_evidence, check_contradictions, check_outcomes,
                            classify_claims, explain_unsourced, recount)
from draft_check import check_draft
from trim import needs_trim, trim_draft
from env_settings import ENV_OVERRIDES
import research_agent as _research_mod

MANIFEST_VERSION = 1
# Cap on the stored draft-to-final diff, so a runaway revision can't bloat
# the manifest.
MAX_DIFF_CHARS = 200_000

OUTPUT_DIR = Path("output")
SANDBOX_ROOT = OUTPUT_DIR / "sandboxes"
OUTPUT_DIR.mkdir(exist_ok=True)
SANDBOX_ROOT.mkdir(exist_ok=True)

# Heartbeats are keepalives — broadcast them but never buffer (meaningless and
# noisy on replay). The buffer is capped so a long run can't grow unbounded; the
# terminal event is also kept in ``final_event`` so a late joiner always learns
# the outcome even if buffer trimming ever reached it.
_NO_BUFFER_TYPES = {"heartbeat"}
_MAX_BUFFER = 4000


@dataclass
class BookJob:
    book_id: str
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


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


def _corpus_record(pipeline_result: Any) -> dict:
    """Topic assignments from the pipeline, by story index. Story text itself
    lives in <stem>_sources.json; indices here match its `story-N` ids."""
    if pipeline_result is None:
        return {}
    stories = pipeline_result.stories
    return {
        "num_stories": len(stories),
        "broad_topics": {k: list(v) for k, v in pipeline_result.broad_topics.items()},
        "specific_topics": {k: list(v) for k, v in pipeline_result.specific_topics.items()},
        "stories": [
            {"index": i, "title": s.get("title", ""), "date": s.get("date", ""),
             "author": s.get("author", ""), "organization": s.get("organization", ""),
             "content_type": s.get("content_type", "article"),
             "chars": len(s.get("content", "") or "")}
            for i, s in enumerate(stories)
        ],
    }


def _draft_diff(draft: str, final: str) -> dict:
    """Line-level summary of what the research agent changed."""
    draft_lines = draft.splitlines()
    final_lines = final.splitlines()
    diff = "\n".join(difflib.unified_diff(
        draft_lines, final_lines, fromfile="draft.md", tofile="final.md", lineterm="", n=1))
    added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
    return {
        "changed": draft != final,
        "lines_added": added,
        "lines_removed": removed,
        "unified_diff": diff[:MAX_DIFF_CHARS],
        "truncated": len(diff) > MAX_DIFF_CHARS,
    }


# ── Web-claim basis ──────────────────────────────────────────────────────────
# Every web-added line comes from a fact the research agent submitted with a
# verbatim quote, which the app checked against the page it fetched
# (research_facts.check_fact). Each web entry is matched back to its fact, so
# the reader can show the quote and page. A web entry that matches no
# accepted fact means text reached the book without that check, and is
# labeled "unverified"; the evaluation treats any as a failure.

def _fact_keys(facts: List[dict]) -> Dict[str, dict]:
    """Each accepted fact by the claim keys its inserted text produces."""
    by_key: Dict[str, dict] = {}
    for f in facts:
        # A fact inserted as a bullet is one claim however many sentences it
        # has; inserted into a paragraph, each sentence is its own claim.
        # Index both forms.
        by_key[_claim_key(f.get("text", ""))] = f
        for seg in _segment_markdown(f.get("text", "")):
            if seg["needs_embedding"]:
                by_key[_claim_key(seg["content"])] = f
    return by_key


def mark_prior_web_facts(entries: dict, prior_facts: List[dict]) -> int:
    """Label as web claims the entries that earlier research runs inserted.

    The matcher calls a claim web when it is missing from the draft it was
    given. In an update the draft is the existing book, which already holds
    those facts, so they would pass as the reporter's own stories' claims.
    Returns how many entries were relabeled."""
    by_key = _fact_keys(prior_facts)
    n = 0
    for e in entries.get("entries", []):
        if e.get("passthrough") or e.get("provenance") == "web":
            continue
        if _claim_key(e.get("content", "")) in by_key:
            e["provenance"] = "web"
            e["origin"] = "research"
            n += 1
    entries.setdefault("stats", {})["research_added"] = entries.get("stats", {}).get("research_added", 0) + n
    return n


def tag_web_facts(entries: dict, research_trace: dict) -> Dict[str, int]:
    facts = research_trace.get("facts_accepted") or []
    by_key = _fact_keys(facts)
    counts = {"quoted": 0, "unverified": 0}
    for e in entries.get("entries", []):
        if e.get("provenance") != "web":
            continue
        fact = by_key.get(_claim_key(e.get("content", "")))
        if fact is None:
            e["web_basis"] = "unverified"
            counts["unverified"] += 1
            continue
        e["web_basis"] = "quoted"
        e["web_fact_id"] = fact["id"]
        e["web_support"] = {k: fact.get(k, "") for k in ("url", "final_url", "title", "source_name", "quote")}
        e["web_support"]["quote_parts"] = fact.get("quote_parts") or [fact.get("quote", "")]
        counts["quoted"] += 1
    return counts


def _title_from_markdown(md: str) -> Optional[str]:
    """The real document title is the first H1 of the generated markdown."""
    for line in md.splitlines():
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m:
            return m.group(1).strip()
    return None


def _chat_effort(chat_provider: Any) -> Optional[str]:
    """The effort level the writing model runs at, or None if it takes none
    (an older Claude model, or Ollama)."""
    if type(chat_provider).__name__ != "AnthropicChatProvider":
        return None
    return model_caps.effort_for(getattr(chat_provider, "agent_model", ""))


def _research_record() -> dict:
    record = dict(_research_mod.research_provider())
    if record.get("provider") == "anthropic":
        record["effort"] = model_caps.effort_for(record.get("model") or "")
    return record


def _record_stage(manifest: dict, name: str, started: float) -> None:
    manifest["stages"][name] = {"started_at": started, "seconds": round(time.time() - started, 1)}


def _with_instructions(text: str, **more) -> dict:
    """The keyword for a step that takes the reporter's instructions, or
    nothing when there are none, so a book without them makes the same
    calls it always did."""
    return {"instructions": text, **more} if text else {}


async def _run_research_step(
    *,
    markdown: str,
    filename: str,
    sandbox_dir: Path,
    anthropic_key: str,
    emit: Callable[[dict], Awaitable[None]],
    research_trace: dict,
    manifest: dict,
    web_research: bool = True,
    prior_facts: Optional[List[dict]] = None,
    refresh: bool = False,
    instructions: str = "",
) -> str:
    """Run the research agent on ``markdown`` and return the revised book, or
    ``markdown`` unchanged when research is off or fails. Records the
    draft-to-final diff in ``manifest["research_changes"]``.

    ``prior_facts`` and ``refresh`` are for updating an existing book: the
    facts it already has are not re-added, and the agent is told to look for
    what has happened since."""
    research_result: str | None = None
    if not web_research:
        await emit({"type": "research_skipped"})
    else:
        await emit({"type": "research_started", "filename": filename})
        (sandbox_dir / filename).write_text(markdown, encoding="utf-8")

        async def on_research_progress(stage, detail):
            await emit({"type": "research_progress", "stage": stage, "detail": detail})

        async def on_research_tool_status(tool_name, desc, detail):
            await emit({"type": "research_tool_status", "tool_name": tool_name, "tool": desc, "detail": detail})

        async def on_research_text(text):
            await emit({"type": "research_message", "text": text})

        extra = {}
        if prior_facts:
            extra["prior_facts"] = prior_facts
        if refresh:
            extra["refresh"] = True
        extra.update(_with_instructions(instructions))
        try:
            research_result = await run_research_agent(
                sandbox_dir=sandbox_dir,
                markdown_filename=filename,
                anthropic_api_key=anthropic_key,
                on_progress=on_research_progress,
                on_tool_status=on_research_tool_status,
                on_text=on_research_text,
                trace=research_trace,
                **extra,
            )
        except Exception as e:
            traceback.print_exc()
            manifest["errors"].append(f"research: {type(e).__name__}: {e}")
            await emit({"type": "error",
                        "text": f"Research agent failed ({type(e).__name__}: {e}). Using draft."})

    # The research agent receives the draft in its sandbox, enriches it with
    # web research, and returns the full revised document. Use it directly
    # when available; fall back to the unenriched draft otherwise.
    if research_result and research_result.strip():
        revised_markdown = research_result
    else:
        revised_markdown = markdown

    if web_research:
        await emit({"type": "research_complete"})
    manifest["research_changes"] = _draft_diff(markdown, revised_markdown)
    return revised_markdown


async def _run_citation_step(
    *,
    stories: List[dict],
    embed_client,
    chat_provider: ChatProvider,
    draft_markdown: str,
    revised_markdown: str,
    research_trace: dict,
    manifest: dict,
    emit: Callable[[dict], Awaitable[None]],
    prior_facts: Optional[List[dict]] = None,
):
    """Match every claim in ``revised_markdown`` to passages in ``stories``.

    ``prior_facts`` are web facts inserted by earlier runs on this book; their
    claims stay labeled as web claims with their quotes and pages.

    Returns ``(entries, sources)`` for the caller to write, or ``None`` when
    citations were skipped (no embedding provider) or failed. In both cases
    the reason is recorded in ``manifest["errors"]`` and emitted, and the book
    is still usable as raw Markdown."""
    loop = asyncio.get_event_loop()

    async def on_heartbeat():
        await emit({"type": "heartbeat"})

    if embed_client is None:
        manifest["errors"].append("citations: embedding provider not configured")
        print("[jobs] embed_client is None — skipping citation matching "
              "(see the traceback near job start, if any, for why construction failed)", flush=True)
        await emit({"type": "error",
                    "text": "Embedding provider not configured; skipping citation matching."})
        return None

    cpq: _queue.Queue = _queue.Queue()
    # Each matcher step, when it began and its last message, for the
    # build timeline.
    cite_steps: list = []

    def on_matcher_progress(stage, fraction, detail):
        if not cite_steps or cite_steps[-1]["stage"] != stage:
            cite_steps.append({"t": round(time.time(), 1), "stage": stage, "detail": detail})
        else:
            cite_steps[-1]["detail"] = detail
        cpq.put({"stage": stage, "fraction": fraction, "detail": detail})

    def run_matcher():
        source_embeddings = embed_source_stories(stories, embed_client, on_matcher_progress)
        entries = markdown_to_beatbook_entries(
            revised_markdown, source_embeddings, embed_client, on_matcher_progress,
            draft_markdown=draft_markdown,
        )
        trace_for_tags = research_trace
        if prior_facts:
            mark_prior_web_facts(entries, prior_facts)
            trace_for_tags = {**research_trace,
                              "facts_accepted": list(prior_facts) + list(research_trace.get("facts_accepted") or [])}
        entries.setdefault("stats", {})["web_basis"] = tag_web_facts(entries, trace_for_tags)
        # A claim that someone won, lost or was fired needs a passage
        # that says so, not just one about the same race or dispute.
        outcomes_dropped = check_outcomes(entries, source_embeddings)
        # Facts the embedding match missed: cite a story stretch that
        # states the same names, figures and dates.
        on_matcher_progress("anchors", 0.9, "Looking for names, figures and dates in the stories…")
        anchored = add_anchor_evidence(entries, source_embeddings)
        # Sort what is still unsourced into facts, analysis and suggestions.
        on_matcher_progress("sorting", 0.95, "Separating facts from analysis…")
        sorting = classify_claims(entries, chat_provider)
        # Facts just below the cutoff: cite a passage that shares a
        # distinctive figure or date, or two names, with the claim.
        # Outcomes are checked again for the claims this cites.
        near_cited = add_near_evidence(entries, source_embeddings)
        check_outcomes(entries, source_embeddings)
        # A claim that pins the opposite outcome on a person than a story
        # does ("Steele won" against "Steele lost") is flagged, not cited.
        contradicted = check_contradictions(entries, source_embeddings)
        recount(entries)
        # Has a story already done one of the ideas the book suggests?
        on_matcher_progress("ideas", 0.98, "Checking story ideas against the coverage…")
        entries["stats"]["idea_check"] = check_story_ideas(entries, source_embeddings, embed_client, chat_provider)
        entries["stats"]["claim_sorting"] = sorting
        entries["stats"]["unsourced_reasons"] = explain_unsourced(entries, source_embeddings)
        entries["stats"]["cited_by_anchors"] = anchored
        entries["stats"]["near_added"] = near_cited
        entries["stats"]["contradicted"] = contradicted
        # The anchor pass cites some of the dropped claims again, from a
        # stretch that does report the outcome; count what's left.
        entries["stats"]["outcome_dropped"] = outcomes_dropped
        entries["stats"]["outcome_not_stated"] = sum(
            1 for e in entries.get("entries", []) if e.get("outcome_not_stated"))
        sources = build_sources_file(stories, source_embeddings)
        return entries, sources

    await emit({"type": "citation_progress", "stage": "starting",
                "fraction": 0.0, "detail": "Embedding source passages…"})

    future = loop.run_in_executor(None, run_matcher)
    last_sent = loop.time()
    while not future.done():
        try:
            msg = cpq.get_nowait()
            await emit({"type": "citation_progress", **msg})
            last_sent = loop.time()
        except _queue.Empty:
            # A slow embedding batch (e.g. local CPU-bound Ollama) can
            # leave the queue empty for a long stretch; without bytes
            # flowing, a proxy can treat the WebSocket as dead.
            if loop.time() - last_sent > 10:
                await on_heartbeat()
                last_sent = loop.time()
            await asyncio.sleep(0.15)
    while not cpq.empty():
        msg = cpq.get_nowait()
        await emit({"type": "citation_progress", **msg})

    try:
        entries, sources = future.result()
    except Exception as e:
        traceback.print_exc()
        manifest["errors"].append(f"citations: {type(e).__name__}: {e}")
        await emit({"type": "error",
                    "text": f"Citation matching failed: {e}. The raw Markdown is still available."})
        return None

    manifest["citations"] = {
        "calibration": entries.get("calibration", {}),
        "stats": entries.get("stats", {}),
        "steps": cite_steps,
    }
    if hasattr(embed_client, "stats"):
        # How many embeddings came from the disk cache (embed_cache.py).
        manifest["citations"]["embedding_cache"] = {k: v for k, v in embed_client.stats().items() if k != "file"}
    manifest.setdefault("research_changes", {})["replaced_claims"] = entries.get("replaced_draft_claims", [])
    return entries, sources


async def run_generation(
    book_id: str,
    pipeline_result: Any,
    selected_topics: List[str],
    emit: Callable[[dict], Awaitable[None]],
    anthropic_key: str,
    embed_client=None,
    style: str = "narrative",
    target_words: int = 2000,
    chat_provider: Optional[ChatProvider] = None,
    web_research: bool = True,
    custom_instructions: str = "",
) -> None:
    """Run one beat book end to end. Never raises — terminal state is recorded
    in the store and emitted as a ``beat_book`` or ``error`` event."""
    book = store.get_book(book_id)
    # Stem is reserved+frozen at create_book time; force all output paths onto it
    # so two corpora with the same top topic can never overwrite each other.
    stem = book["stem"] if book else f"beat_book_{book_id}"
    filename = f"{stem}.md"

    # Anthropic is needed only by the steps that use it: writing, unless an
    # Ollama model writes, and web research when it's on and runs on Claude.
    # An all-Ollama setup, or Ollama writing with research off, needs no key.
    writes_on_anthropic = (type(chat_provider).__name__ == "AnthropicChatProvider" if chat_provider is not None
                           else os.environ.get("CHAT_PROVIDER", "anthropic").strip().lower() != "ollama")
    research_on_anthropic = web_research and _research_mod.research_provider()["provider"] == "anthropic"
    if not anthropic_key and (writes_on_anthropic or research_on_anthropic):
        why = "web research" if research_on_anthropic and not writes_on_anthropic else "this build"
        store.update_book(book_id, status="failed", error=f"ANTHROPIC_API_KEY not configured ({why} needs it).")
        await emit({"type": "error", "text": f"ANTHROPIC_API_KEY not configured ({why} needs it)."})
        await emit({"type": "status", "status": "failed"})
        return

    store.update_book(book_id, status="generating", target_words=target_words, web_research=web_research)
    await emit({"type": "status", "status": "generating"})

    # ── Build manifest: a durable record of how this book was made ──────────
    if chat_provider is None:
        chat_provider = get_chat_provider(api_key=anthropic_key)
    t_start = time.time()
    agent_trace: dict = {}
    research_trace: dict = {} if web_research else {"skipped": True}
    manifest: dict = {
        "manifest_version": MANIFEST_VERSION,
        "book_id": book_id,
        "stem": stem,
        "started_at": t_start,
        "style": style,
        "target_words": target_words,
        "custom_instructions": custom_instructions,
        "selected_topics": list(selected_topics),
        "providers": {
            "chat": {
                "provider": type(chat_provider).__name__,
                "explore_model": getattr(chat_provider, "explore_model", ""),
                "write_model": getattr(chat_provider, "agent_model", ""),
                "label_model": getattr(chat_provider, "label_model", ""),
                "normalize_model": getattr(chat_provider, "normalize_model", ""),
                "effort": _chat_effort(chat_provider),
            },
            "embeddings": {
                "provider": get_embed_provider(),
                "model": getattr(embed_client, "model_name", None) if embed_client else None,
            },
            "research": (_research_record() if web_research
                         else {"provider": None, "model": None, "skipped": True}),
        },
        "web_research": web_research,
        "egress": egress_summary(web_research),
        # .env settings a shell variable overrode when the server started.
        "settings_from_shell": list(ENV_OVERRIDES),
        "corpus": _corpus_record(pipeline_result),
        "stages": {},
        "agent": agent_trace,
        "research": research_trace,
        "citations": {},
        "research_changes": {},
        "errors": [],
    }
    manifest_path = OUTPUT_DIR / f"{stem}.manifest.json"

    def _stage(name: str, started: float) -> None:
        _record_stage(manifest, name, started)

    def _save_manifest(status: str) -> None:
        manifest["status"] = status
        manifest["finished_at"] = time.time()
        manifest["seconds"] = round(manifest["finished_at"] - t_start, 1)
        try:
            _write_json(manifest_path, manifest)
        except Exception:
            traceback.print_exc()

    t_agent = time.time()

    loop = asyncio.get_event_loop()
    sandbox_dir = SANDBOX_ROOT / book_id
    sandbox_dir.mkdir(parents=True, exist_ok=True)

    # ── Agent callbacks (ported from the old agent_ws; ws.send_json -> emit) ──
    async def on_message(text: str):
        await emit({"type": "message", "text": text})

    async def on_heartbeat():
        await emit({"type": "heartbeat"})

    async def on_tool_status(tool_name: str, tool_desc: str, detail: str, story_count: int = 0):
        await emit({
            "type": "tool_status", "tool_name": tool_name, "tool": tool_desc,
            "detail": detail, "story_count": story_count,
        })

    async def on_agent_progress(pct: float, label: str):
        await emit({"type": "agent_progress", "pct": pct, "label": label})

    book_written = False

    async def on_exploration_done(context_doc: str):
        pass

    async def on_beat_book(_agent_filename: str, markdown: str):
        """Run research on the real draft, write outputs, run citations."""
        nonlocal book_written

        # 1. Persist the raw draft.
        _stage("write", t_agent)
        # A draft far over its word target gets one editing pass. The
        # untrimmed text is kept, and the build record says what was cut.
        if needs_trim(markdown, target_words):
            t_trim = time.time()
            await emit({"type": "message", "text": f"The draft is {len(markdown.split()):,} words "
                        f"against a target of {target_words:,}. Asking the model to trim it…"})
            trimmed, trim_record = await loop.run_in_executor(
                None, lambda: trim_draft(markdown, target_words, chat_provider,
                                         _final_max_tokens(target_words), **_with_instructions(custom_instructions)))
            if trim_record.get("used"):
                (OUTPUT_DIR / f"{stem}.untrimmed.md").write_text(markdown, encoding="utf-8")
                trim_record["changes"] = _draft_diff(markdown, trimmed)
                markdown = trimmed
            manifest["trim"] = trim_record
            _stage("trim", t_trim)
            await emit({"type": "message", "text": trim_record.get("reason", "")})
        (OUTPUT_DIR / f"{stem}.draft.md").write_text(markdown, encoding="utf-8")
        t_research = time.time()

        # 2-3. Research the draft (unless the reporter turned web research off)
        #      and take the revised book when there is one.
        revised_markdown = await _run_research_step(
            markdown=markdown, filename=filename, sandbox_dir=sandbox_dir,
            anthropic_key=anthropic_key, emit=emit, research_trace=research_trace,
            manifest=manifest, web_research=web_research, instructions=custom_instructions)
        if web_research:
            _stage("research", t_research)

        # 4. Canonical markdown.
        (OUTPUT_DIR / filename).write_text(revised_markdown, encoding="utf-8")

        # Label a damaged draft (reasoning left in, the book written twice)
        # instead of presenting it as an ordinary finished book.
        verdict = check_draft(revised_markdown, target_words,
                              continuations=(agent_trace.get("final_write") or {}).get("continuation_rounds"))
        manifest["draft_check"] = verdict
        store.update_book(book_id, warning=" ".join(verdict["problems"]))
        if not verdict["ok"]:
            await emit({"type": "error", "text": "This book may be damaged. " + " ".join(verdict["problems"])})
        await emit({"type": "beat_book_markdown_saved", "filename": filename})

        final_title = _title_from_markdown(markdown) or _title_from_markdown(revised_markdown) or (book["title"] if book else stem)

        def _finish_ready():
            """Mark ready + emit the terminal beat_book event (shared by the
            success and citation-skipped/failed-but-markdown-exists paths)."""
            store.update_book(book_id, status="ready", title=final_title,
                              write_model=str(getattr(chat_provider, "agent_model", "") or ""))

        async def _emit_beat_book():
            await emit({
                "type": "beat_book",
                "filename": filename,
                "markdown_path": f"/books/{quote(book_id)}/files/markdown",
                "stem": stem,
            })

        # 5. Citation matching (embeddings). If unavailable, the book is
        #    still usable as raw markdown - mark ready and deliver it.
        t_cite = time.time()
        cited = await _run_citation_step(
            stories=pipeline_result.stories, embed_client=embed_client,
            chat_provider=chat_provider, draft_markdown=markdown,
            revised_markdown=revised_markdown, research_trace=research_trace,
            manifest=manifest, emit=emit)
        if cited is None:
            # Skipped or failed; the reason is in the manifest and was emitted.
            _finish_ready()
            await _emit_beat_book()
            book_written = True
            return
        entries, sources = cited
        (OUTPUT_DIR / f"{stem}.json").write_text(
            json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        (OUTPUT_DIR / f"{stem}_sources.json").write_text(
            json.dumps(sources, indent=2, ensure_ascii=False), encoding="utf-8")
        _stage("citations", t_cite)

        _finish_ready()
        await _emit_beat_book()
        book_written = True

    # ── Run the agent loop ───────────────────────────────────────────────────
    try:
        await run_agent(
            pipeline_result=pipeline_result,
            provider=chat_provider,
            on_message=on_message,
            on_beat_book=on_beat_book,
            on_tool_status=on_tool_status,
            on_heartbeat=on_heartbeat,
            on_agent_progress=on_agent_progress,
            on_exploration_done=on_exploration_done,
            selected_topics=selected_topics,
            style=style,
            target_words=target_words,
            trace=agent_trace,
            **_with_instructions(custom_instructions, web_research=web_research),
        )
    except Exception as e:
        traceback.print_exc()
        manifest["errors"].append(f"agent: {type(e).__name__}: {e}")
        _save_manifest("failed")
        store.update_book(book_id, status="failed", error=f"{type(e).__name__}: {e}")
        await emit({"type": "error", "text": f"Agent error ({type(e).__name__}): {e}"})
        await emit({"type": "status", "status": "failed"})
        return

    # The agent can exit without producing a beat book (e.g. persistent rate
    # limits). Treat that as a failure so the dot doesn't hang on "generating".
    _save_manifest("ready" if book_written else "failed")
    if not book_written:
        store.update_book(book_id, status="failed",
                          error="agent finished without producing a beat book")
        await emit({"type": "error",
                    "text": "The agent finished without producing a beat book. Please try again."})
        await emit({"type": "status", "status": "failed"})
    else:
        await emit({"type": "status", "status": "ready"})


# ── Updating an existing book ────────────────────────────────────────────────

UPDATE_KINDS = ("stories", "research")


def _read_json_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _facts_so_far(manifest: dict) -> List[dict]:
    """Every web fact a book's earlier research runs put in it. Each run's own
    facts are in ``research.facts_accepted``; the runs before it are in
    ``research.prior_facts``."""
    research = manifest.get("research") or {}
    return list(research.get("prior_facts") or []) + list(research.get("facts_accepted") or [])


def _write_files_together(files: Dict[Path, str]) -> None:
    """Write every file to a temporary name and then move each into place, so a
    failure while writing leaves the existing files alone."""
    staged: List[tuple] = []
    try:
        for path, text in files.items():
            tmp = path.with_name(path.name + ".tmp")
            staged.append((tmp, path))
            tmp.write_text(text, encoding="utf-8")
    except Exception:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        raise
    for tmp, path in staged:
        os.replace(tmp, path)


async def run_update(
    book_id: str,
    kind: str,
    new_stories: Optional[List[dict]],
    emit: Callable[[dict], Awaitable[None]],
    anthropic_key: str,
    make_embed_client: Callable[[Optional[str]], Any],
    chat_provider: Optional[ChatProvider] = None,
) -> None:
    """Update a finished book. Never raises.

    ``kind="stories"`` adds ``new_stories`` to the book's corpus and has the
    writing agent revise the book with what they add; it does no web research.
    ``kind="research"`` reruns web research on the book as it stands. Either way the book only
    grows: every claim and heading in it must survive, and the result is
    checked for that before anything is saved.

    The book's files are replaced only after every step has succeeded, after
    the old ones are saved as a version. Any failure leaves the book exactly as
    it was, ``ready``, with ``update_error`` saying what went wrong.
    ``make_embed_client(model)`` builds the embedding client for the model the
    book's citations were made with."""
    book = store.get_book(book_id)
    if book is None:
        return
    stem = book["stem"]
    filename = f"{stem}.md"
    adding = kind == "stories"
    # What the reporter asked for when the book was built still applies.
    instructions = str(book.get("custom_instructions") or "")
    loop = asyncio.get_event_loop()
    sandbox_dir = SANDBOX_ROOT / book_id

    async def fail(text: str, details: Optional[dict] = None) -> None:
        store.update_book(book_id, status="ready", update_error=text)
        if details:
            try:
                sandbox_dir.mkdir(parents=True, exist_ok=True)
                _write_json(sandbox_dir / "update_failed.json", {"kind": kind, "reason": text, **details})
            except Exception:
                traceback.print_exc()
        await emit({"type": "error", "text": text, "update": True})
        await emit({"type": "status", "status": "ready"})

    if kind not in UPDATE_KINDS:
        return await fail(f"Unknown update '{kind}'.")

    old_manifest = _read_json_file(OUTPUT_DIR / f"{stem}.manifest.json")
    # The two updates are separate: adding stories never searches the web, whatever the
    # book was built with. "Refresh web research" is the action that does.
    do_research = kind == "research"

    # The same key rules as a build: Anthropic is needed only by the steps that use it. The chat
    # model writes the revision and also sorts unsourced claims when citing, so either kind needs it.
    chat_on_anthropic = (
        type(chat_provider).__name__ == "AnthropicChatProvider" if chat_provider is not None
        else os.environ.get("CHAT_PROVIDER", "anthropic").strip().lower() != "ollama")
    research_on_anthropic = do_research and _research_mod.research_provider()["provider"] == "anthropic"
    if not anthropic_key and (chat_on_anthropic or research_on_anthropic):
        why = "web research" if research_on_anthropic and not chat_on_anthropic else "this update"
        return await fail(f"ANTHROPIC_API_KEY not configured ({why} needs it).")

    store.update_book(book_id, status="updating", update_error="")
    await emit({"type": "status", "status": "updating"})
    try:
        if chat_provider is None:
            chat_provider = get_chat_provider(api_key=anthropic_key)
        t_start = time.time()

        # 1. The book as it is now: its stories, topics and text.
        try:
            pipeline_result, embed_model = await loop.run_in_executor(
                None, lambda: book_loader.load_corpus(book, OUTPUT_DIR))
            current_md = (OUTPUT_DIR / filename).read_text(encoding="utf-8")
        except (book_loader.CorpusError, OSError) as e:
            return await fail(f"This book can't be updated: {e}")
        try:
            embed_client = make_embed_client(embed_model)
        except Exception:
            traceback.print_exc()
            embed_client = None
        if embed_client is None:
            return await fail("The embedding provider isn't available, so this book can't be updated. "
                              "Check the server's embedding settings.")
        checker = update.preservation_checker(current_md)
        prior_facts = _facts_so_far(old_manifest)

        manifest: dict = {
            "manifest_version": MANIFEST_VERSION,
            "book_id": book_id,
            "stem": stem,
            "started_at": t_start,
            "style": book.get("style", "narrative"),
            "target_words": revise_target_words(len(current_md.split())),
            "custom_instructions": instructions,
            "selected_topics": list(book.get("selected_topics") or []),
            "providers": {
                "chat": {
                    "provider": type(chat_provider).__name__,
                    "explore_model": getattr(chat_provider, "explore_model", ""),
                    "write_model": getattr(chat_provider, "agent_model", ""),
                    "label_model": getattr(chat_provider, "label_model", ""),
                    "normalize_model": getattr(chat_provider, "normalize_model", ""),
                    "effort": _chat_effort(chat_provider),
                },
                "embeddings": {
                    "provider": get_embed_provider(),
                    "model": getattr(embed_client, "model_name", None) or embed_model,
                },
                "research": (_research_record() if do_research
                             else {"provider": None, "model": None, "skipped": True}),
            },
            "web_research": do_research,
            "egress": egress_summary(do_research),
            "settings_from_shell": list(ENV_OVERRIDES),
            "stages": {},
            "agent": {"skipped": True},
            "research": {},
            "citations": {},
            "research_changes": {},
            "errors": [],
        }

        # 2. Add stories: merge, file under topics, and have the agent revise the book.
        merge = None
        assignment = None
        revised_md = current_md
        title_restored = False
        agent_trace: dict = {}
        if adding:
            merge = update.merge_new_stories(pipeline_result.stories, new_stories or [])
            if not merge.new_indices:
                n = len(new_stories or [])
                store.update_book(book_id, status="ready", update_error="")
                await emit({"type": "update_unchanged",
                            "text": f"Nothing to add: {'the story' if n == 1 else f'all {n} stories'} "
                                    "you added " + ("is" if n == 1 else "are") + " already in the book.",
                            "duplicates": merge.duplicates})
                await emit({"type": "status", "status": "ready"})
                return
            with_new = replace(pipeline_result, stories=merge.stories)
            candidates = [t for t in (book.get("selected_topics") or []) if t in pipeline_result.broad_topics] or None
            t_topics = time.time()
            assignment = await loop.run_in_executor(
                None, lambda: update.assign_topics(with_new, merge.new_indices, embed_client,
                                                   candidate_topics=candidates))
            _record_stage(manifest, "topics", t_topics)
            await emit({"type": "update_started", "kind": kind, "stories_added": len(merge.new_indices),
                        "duplicates": merge.duplicates,
                        "topics": sorted(set(assignment.assigned.values()))})
            stories_all = merge.stories
            merged_result = assignment.merged

            captured: List[str] = []

            async def on_beat_book(_name: str, markdown: str):
                captured.append(markdown)

            async def on_message(text: str):
                await emit({"type": "message", "text": text})

            async def on_heartbeat():
                await emit({"type": "heartbeat"})

            async def on_tool_status(tool_name: str, tool_desc: str, detail: str, story_count: int = 0):
                await emit({"type": "tool_status", "tool_name": tool_name, "tool": tool_desc,
                            "detail": detail, "story_count": story_count})

            async def on_agent_progress(pct: float, label: str):
                await emit({"type": "agent_progress", "pct": pct, "label": label})

            t_agent = time.time()
            manifest["agent"] = agent_trace
            await run_agent(
                pipeline_result=assignment.scoped,
                provider=chat_provider,
                on_message=on_message,
                on_beat_book=on_beat_book,
                on_tool_status=on_tool_status,
                on_heartbeat=on_heartbeat,
                on_agent_progress=on_agent_progress,
                selected_topics=list(assignment.scoped.topics),
                style=book.get("style") or "narrative",
                target_words=book.get("target_words") or 2000,
                trace=agent_trace,
                existing_book=current_md,
                check_preserved=checker,
                # Adding stories never searches the web.
                **_with_instructions(instructions, web_research=False),
            )
            _record_stage(manifest, "write", t_agent)
            if not captured:
                return await fail("The writing agent finished without producing a revised book, "
                                  "so the book was left as it was. Please try again.",
                                  {"agent": agent_trace})
            revised_md, title_restored = update.restore_title(current_md, captured[-1])
            lost = checker(revised_md)
            if lost:
                return await fail(
                    f"The revision dropped or changed {len(lost)} existing "
                    f"sentence{'s' if len(lost) != 1 else ''} or heading{'s' if len(lost) != 1 else ''}, "
                    "so the book was left as it was.",
                    {"missing": lost, "revised_markdown": revised_md, "agent": agent_trace})
        else:
            await emit({"type": "update_started", "kind": kind, "stories_added": 0,
                        "duplicates": [], "topics": []})
            stories_all = pipeline_result.stories
            merged_result = pipeline_result

        # 3. Web research, for a refresh only (earlier facts are not repeated).
        research_trace: dict = {} if do_research else {"skipped": True, "prior_facts": prior_facts}
        manifest["research"] = research_trace
        t_research = time.time()
        final_md = await _run_research_step(
            markdown=revised_md, filename=filename, sandbox_dir=sandbox_dir,
            anthropic_key=anthropic_key, emit=emit, research_trace=research_trace,
            manifest=manifest, web_research=do_research, prior_facts=prior_facts,
            refresh=kind == "research", instructions=instructions)
        if do_research:
            _record_stage(manifest, "research", t_research)
        # A run that died early may not have recorded the facts it was given;
        # the next update needs them to keep earlier web claims' quotes.
        research_trace.setdefault("prior_facts", prior_facts)
        research_errors = [e for e in manifest["errors"] if e.startswith("research:")]
        if not adding and research_errors:
            # Research was the whole update. "Nothing new" would be untrue.
            return await fail(f"Web research failed ({research_errors[-1][len('research: '):]}), "
                              "so the book was left as it was.")
        if not adding and final_md == current_md:
            store.update_book(book_id, status="ready", update_error="")
            await emit({"type": "update_unchanged",
                        "text": "The research turned up nothing new to add, so the book is unchanged.",
                        "duplicates": []})
            await emit({"type": "status", "status": "ready"})
            return

        # 4. Cite the whole book over the whole corpus.
        t_cite = time.time()
        cited = await _run_citation_step(
            stories=stories_all, embed_client=embed_client, chat_provider=chat_provider,
            draft_markdown=revised_md, revised_markdown=final_md, research_trace=research_trace,
            manifest=manifest, emit=emit, prior_facts=prior_facts)
        if cited is None:
            # A book whose text and citations disagree is worse than an old one.
            reason = (manifest["errors"] or ["citation matching failed"])[-1]
            return await fail(f"Citation matching failed ({reason}), so the book was left as it was.")
        entries, sources = cited
        _record_stage(manifest, "citations", t_cite)

        lost = checker(final_md)
        if lost:
            return await fail(f"The finished book is missing {len(lost)} existing sentence"
                              f"{'s' if len(lost) != 1 else ''} or heading{'s' if len(lost) != 1 else ''}, "
                              "so it was left as it was.",
                              {"missing": lost, "revised_markdown": final_md})

        # 5. Everything worked: save the old files as a version, then replace them.
        verdict = check_draft(final_md, revise_target_words(len(current_md.split())),
                              continuations=(agent_trace.get("final_write") or {}).get("continuation_rounds"))
        manifest["draft_check"] = verdict
        changes = _draft_diff(current_md, final_md)
        n = store.snapshot_version(book_id)
        if n is None:
            return await fail("This beat book was removed while it was being updated.")
        manifest["corpus"] = _corpus_record(merged_result)
        manifest["update"] = {
            "kind": kind,
            "from_version": n,
            "to_version": n + 1,
            "stories_added": [
                {"index": i, "title": merge.stories[i].get("title", ""),
                 "topic": assignment.assigned[i], "similarity": assignment.similarity[i]}
                for i in merge.new_indices] if adding else [],
            "duplicates_dropped": merge.duplicates if adding else [],
            "facts_added": len(research_trace.get("facts_accepted") or []),
            "title_restored": title_restored,
            "preservation": {
                "claims_before": len(claims_in_markdown(current_md)),
                "claims_after": len(claims_in_markdown(final_md)),
                "missing": [],
                "agent": agent_trace.get("preservation"),
            },
            "changes": changes,
            "previous_manifest": f"versions/{stem}/v{n}/{stem}.manifest.json",
        }
        manifest["status"] = "ready"
        manifest["finished_at"] = time.time()
        manifest["seconds"] = round(manifest["finished_at"] - t_start, 1)
        try:
            _write_files_together({
                OUTPUT_DIR / filename: final_md,
                OUTPUT_DIR / f"{stem}.draft.md": revised_md,
                OUTPUT_DIR / f"{stem}.json": json.dumps(entries, indent=2, ensure_ascii=False),
                OUTPUT_DIR / f"{stem}_sources.json": json.dumps(sources, indent=2, ensure_ascii=False),
                OUTPUT_DIR / f"{stem}.manifest.json": json.dumps(manifest, indent=2, ensure_ascii=False, default=str),
            })
        except Exception:
            # The live files are still version n, so there is no earlier version n to list.
            store.forget_version(book_id, n)
            raise
        # The trimmed-away draft belonged to the build; it no longer matches the book.
        (OUTPUT_DIR / f"{stem}.untrimmed.md").unlink(missing_ok=True)

        topics = list(book.get("selected_topics") or [])
        if adding and update.NEW_MATERIAL_TOPIC in assignment.assigned.values() \
                and update.NEW_MATERIAL_TOPIC not in topics:
            topics.append(update.NEW_MATERIAL_TOPIC)
        store.update_book(
            book_id, status="ready", version=n + 1, selected_topics=topics, num_topics=len(topics),
            num_stories=len(stories_all), update_error="", warning=" ".join(verdict["problems"]),
            opened_at=None,                  # new material: show the book as unread again
            last_update={"kind": kind, "at": time.time(),
                         "stories_added": len(merge.new_indices) if adding else 0,
                         "facts_added": manifest["update"]["facts_added"],
                         "lines_added": changes["lines_added"]})
        await emit({"type": "beat_book_markdown_saved", "filename": filename})
        if not verdict["ok"]:
            await emit({"type": "error", "update": True,
                        "text": "This book may be damaged. " + " ".join(verdict["problems"])})
        await emit({"type": "update_done", "kind": kind, "version": n + 1,
                    "stories_added": len(merge.new_indices) if adding else 0,
                    "duplicates": merge.duplicates if adding else [],
                    "facts_added": manifest["update"]["facts_added"],
                    "lines_added": changes["lines_added"]})
        await emit({"type": "beat_book", "filename": filename,
                    "markdown_path": f"/books/{quote(book_id)}/files/markdown", "stem": stem})
        await emit({"type": "status", "status": "ready"})
    except Exception as e:
        traceback.print_exc()
        await fail(f"The update failed ({type(e).__name__}: {e}). The book was left as it was.")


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
            emit = make_emit(job)
            updating = job.kind != "build"
            job.status = "updating" if updating else "generating"
            anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
            if updating:
                try:
                    await run_update(
                        book_id, job.kind, job.new_stories, emit, anthropic_key,
                        lambda model: get_embed_client(model_override=model))
                except Exception:
                    # run_update handles its own errors; a backstop, as below.
                    traceback.print_exc()
                    store.update_book(book_id, status="ready", update_error="internal error")
                    try:
                        await emit({"type": "error", "text": "Internal error during the update.", "update": True})
                    except Exception:
                        pass
                finally:
                    rec = store.get_book(book_id)
                    job.status = rec.get("status", "failed") if rec else "failed"
                    job.new_stories = None
                    job.done.set()
                continue
            try:
                embed_clt = get_embed_client(model_override=job.embed_model)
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
                )
            except Exception:
                # run_generation already handles its own errors; this is a backstop
                # so one bad job can never kill the worker.
                traceback.print_exc()
                store.update_book(book_id, status="failed", error="internal error")
                try:
                    await emit({"type": "error", "text": "Internal error during generation."})
                except Exception:
                    pass
            finally:
                rec = store.get_book(book_id)
                job.status = rec.get("status", "failed") if rec else "failed"
                job.pipeline_result = None  # free the corpus; outputs are on disk now
                job.done.set()
        finally:
            job_queue.task_done()
