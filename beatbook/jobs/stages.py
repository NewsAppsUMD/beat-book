"""The steps a build and an update share: web research on a draft, and citing
the finished text against the stories. Both jobs call the writing agent
through ``stages.run_agent`` so one name stands for it.

Progress that originates in executor threads (the citation matcher) is
funnelled through a plain ``queue.Queue`` that the loop drains and re-emits;
``emit`` is never called from a worker thread."""

from __future__ import annotations

import asyncio
import os
import queue as _queue
import time
import traceback
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional

from beatbook.library import store
from beatbook.writing import agent
from beatbook.research import research_agent as _research_mod
from beatbook.research.research_agent import run_research_agent
from beatbook.citations.citation_matcher import _claim_key
from beatbook.citations.citation_matcher import _segment_markdown
from beatbook.citations.citation_matcher import embed_source_stories
from beatbook.citations.citation_matcher import markdown_to_beatbook_entries
from beatbook.citations.citation_matcher import build_sources_file
from beatbook.providers.chat_provider import ChatProvider
from beatbook.citations.idea_check import check_story_ideas
from beatbook.citations.claim_evidence import (add_anchor_evidence, add_near_evidence, check_contradictions, check_outcomes,
                            classify_claims, explain_unsourced, recount)
from beatbook.jobs.build_record import draft_diff


# The writing agent. The build and the update both call it as ``stages.run_agent``,
# so a test or an evaluation can stand in for it in one place.
run_agent = agent.run_agent

SANDBOX_ROOT = store.OUTPUT_DIR / "sandboxes"
SANDBOX_ROOT.mkdir(exist_ok=True)


def missing_key(anthropic_key: str, chat_provider, web_research: bool, job: str) -> str:
    """What to tell the reporter when a step needs an Anthropic key and there is
    none, else "". Anthropic is needed only by the steps that use it: the chat
    model, unless an Ollama model does that work, and web research when it's on
    and runs on Claude. An all-Ollama setup, or Ollama writing with research
    off, needs no key. ``job`` names the work in the message ("this build")."""
    chat_on_anthropic = (type(chat_provider).__name__ == "AnthropicChatProvider" if chat_provider is not None
                         else os.environ.get("CHAT_PROVIDER", "anthropic").strip().lower() != "ollama")
    research_on_anthropic = web_research and _research_mod.research_provider()["provider"] == "anthropic"
    if anthropic_key or not (chat_on_anthropic or research_on_anthropic):
        return ""
    why = "web research" if research_on_anthropic and not chat_on_anthropic else job
    return f"ANTHROPIC_API_KEY not configured ({why} needs it)."


def agent_callbacks(emit: Callable[[dict], Awaitable[None]]) -> dict:
    """The writing agent's progress callbacks, each passing its news to ``emit``."""
    async def on_message(text: str):
        await emit({"type": "message", "text": text})

    async def on_heartbeat():
        await emit({"type": "heartbeat"})

    async def on_tool_status(tool_name: str, tool_desc: str, detail: str, story_count: int = 0):
        await emit({"type": "tool_status", "tool_name": tool_name, "tool": tool_desc,
                    "detail": detail, "story_count": story_count})

    async def on_agent_progress(pct: float, label: str):
        await emit({"type": "agent_progress", "pct": pct, "label": label})

    return {"on_message": on_message, "on_heartbeat": on_heartbeat,
            "on_tool_status": on_tool_status, "on_agent_progress": on_agent_progress}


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


def with_instructions(text: str, **more) -> dict:
    """The keyword for a step that takes the reporter's instructions, or
    nothing when there are none, so a book without them makes the same
    calls it always did."""
    return {"instructions": text, **more} if text else {}


async def run_research_step(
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
        extra.update(with_instructions(instructions))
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
    manifest["research_changes"] = draft_diff(markdown, revised_markdown)
    return revised_markdown


async def run_citation_step(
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
