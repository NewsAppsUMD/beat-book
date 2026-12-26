"""Build one beat book end to end: write, trim, research, cite, record."""

from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from typing import Any, Awaitable, Callable, List, Optional
from urllib.parse import quote

import stages
import store
from agent import _final_max_tokens
from embed_client import get_embed_provider
from chat_provider import ChatProvider, get_chat_provider
from egress import egress_summary
from draft_check import check_draft
from trim import needs_trim, trim_draft
from env_settings import ENV_OVERRIDES
import research_agent as _research_mod
from build_record import (MANIFEST_VERSION, chat_effort, corpus_record, draft_diff, record_stage,
                          research_record, title_from_markdown, write_json)
from stages import run_citation_step, run_research_step, with_instructions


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
                "effort": chat_effort(chat_provider),
            },
            "embeddings": {
                "provider": get_embed_provider(),
                "model": getattr(embed_client, "model_name", None) if embed_client else None,
            },
            "research": (research_record() if web_research
                         else {"provider": None, "model": None, "skipped": True}),
        },
        "web_research": web_research,
        "egress": egress_summary(web_research),
        # .env settings a shell variable overrode when the server started.
        "settings_from_shell": list(ENV_OVERRIDES),
        "corpus": corpus_record(pipeline_result),
        "stages": {},
        "agent": agent_trace,
        "research": research_trace,
        "citations": {},
        "research_changes": {},
        "errors": [],
    }
    manifest_path = store.OUTPUT_DIR / f"{stem}.manifest.json"

    def _stage(name: str, started: float) -> None:
        record_stage(manifest, name, started)

    def _save_manifest(status: str) -> None:
        manifest["status"] = status
        manifest["finished_at"] = time.time()
        manifest["seconds"] = round(manifest["finished_at"] - t_start, 1)
        try:
            write_json(manifest_path, manifest)
        except Exception:
            traceback.print_exc()

    t_agent = time.time()

    loop = asyncio.get_event_loop()
    sandbox_dir = stages.SANDBOX_ROOT / book_id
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
                                         _final_max_tokens(target_words), **with_instructions(custom_instructions)))
            if trim_record.get("used"):
                (store.OUTPUT_DIR / f"{stem}.untrimmed.md").write_text(markdown, encoding="utf-8")
                trim_record["changes"] = draft_diff(markdown, trimmed)
                markdown = trimmed
            manifest["trim"] = trim_record
            _stage("trim", t_trim)
            await emit({"type": "message", "text": trim_record.get("reason", "")})
        (store.OUTPUT_DIR / f"{stem}.draft.md").write_text(markdown, encoding="utf-8")
        t_research = time.time()

        # 2-3. Research the draft (unless the reporter turned web research off)
        #      and take the revised book when there is one.
        revised_markdown = await run_research_step(
            markdown=markdown, filename=filename, sandbox_dir=sandbox_dir,
            anthropic_key=anthropic_key, emit=emit, research_trace=research_trace,
            manifest=manifest, web_research=web_research, instructions=custom_instructions)
        if web_research:
            _stage("research", t_research)

        # 4. Canonical markdown.
        (store.OUTPUT_DIR / filename).write_text(revised_markdown, encoding="utf-8")

        # Label a damaged draft (reasoning left in, the book written twice)
        # instead of presenting it as an ordinary finished book.
        verdict = check_draft(revised_markdown, target_words,
                              continuations=(agent_trace.get("final_write") or {}).get("continuation_rounds"))
        manifest["draft_check"] = verdict
        store.update_book(book_id, warning=" ".join(verdict["problems"]))
        if not verdict["ok"]:
            await emit({"type": "error", "text": "This book may be damaged. " + " ".join(verdict["problems"])})
        await emit({"type": "beat_book_markdown_saved", "filename": filename})

        final_title = title_from_markdown(markdown) or title_from_markdown(revised_markdown) or (book["title"] if book else stem)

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
        cited = await run_citation_step(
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
        (store.OUTPUT_DIR / f"{stem}.json").write_text(
            json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        (store.OUTPUT_DIR / f"{stem}_sources.json").write_text(
            json.dumps(sources, indent=2, ensure_ascii=False), encoding="utf-8")
        _stage("citations", t_cite)

        _finish_ready()
        await _emit_beat_book()
        book_written = True

    # ── Run the agent loop ───────────────────────────────────────────────────
    try:
        await stages.run_agent(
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
            **with_instructions(custom_instructions, web_research=web_research),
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
