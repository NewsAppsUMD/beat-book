"""Update a finished beat book: add stories, or refresh its web research."""

from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import quote

import book_loader
import stages
import store
import update
from agent import revise_target_words
from citation_matcher import claims_in_markdown
from embed_client import get_embed_provider
from chat_provider import ChatProvider, get_chat_provider
from egress import egress_summary
from draft_check import check_draft
from env_settings import ENV_OVERRIDES
import research_agent as _research_mod
from build_record import MANIFEST_VERSION, chat_effort, corpus_record, draft_diff, record_stage, research_record, write_json
from stages import run_citation_step, run_research_step, with_instructions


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
    sandbox_dir = stages.SANDBOX_ROOT / book_id

    async def fail(text: str, details: Optional[dict] = None) -> None:
        store.update_book(book_id, status="ready", update_error=text)
        if details:
            try:
                sandbox_dir.mkdir(parents=True, exist_ok=True)
                write_json(sandbox_dir / "update_failed.json", {"kind": kind, "reason": text, **details})
            except Exception:
                traceback.print_exc()
        await emit({"type": "error", "text": text, "update": True})
        await emit({"type": "status", "status": "ready"})

    if kind not in UPDATE_KINDS:
        return await fail(f"Unknown update '{kind}'.")

    old_manifest = _read_json_file(store.OUTPUT_DIR / f"{stem}.manifest.json")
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
                None, lambda: book_loader.load_corpus(book, store.OUTPUT_DIR))
            current_md = (store.OUTPUT_DIR / filename).read_text(encoding="utf-8")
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
                    "effort": chat_effort(chat_provider),
                },
                "embeddings": {
                    "provider": get_embed_provider(),
                    "model": getattr(embed_client, "model_name", None) or embed_model,
                },
                "research": (research_record() if do_research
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
            record_stage(manifest, "topics", t_topics)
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
            await stages.run_agent(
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
                **with_instructions(instructions, web_research=False),
            )
            record_stage(manifest, "write", t_agent)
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
        final_md = await run_research_step(
            markdown=revised_md, filename=filename, sandbox_dir=sandbox_dir,
            anthropic_key=anthropic_key, emit=emit, research_trace=research_trace,
            manifest=manifest, web_research=do_research, prior_facts=prior_facts,
            refresh=kind == "research", instructions=instructions)
        if do_research:
            record_stage(manifest, "research", t_research)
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
        cited = await run_citation_step(
            stories=stories_all, embed_client=embed_client, chat_provider=chat_provider,
            draft_markdown=revised_md, revised_markdown=final_md, research_trace=research_trace,
            manifest=manifest, emit=emit, prior_facts=prior_facts)
        if cited is None:
            # A book whose text and citations disagree is worse than an old one.
            reason = (manifest["errors"] or ["citation matching failed"])[-1]
            return await fail(f"Citation matching failed ({reason}), so the book was left as it was.")
        entries, sources = cited
        record_stage(manifest, "citations", t_cite)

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
        changes = draft_diff(current_md, final_md)
        n = store.snapshot_version(book_id)
        if n is None:
            return await fail("This beat book was removed while it was being updated.")
        manifest["corpus"] = corpus_record(merged_result)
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
                store.OUTPUT_DIR / filename: final_md,
                store.OUTPUT_DIR / f"{stem}.draft.md": revised_md,
                store.OUTPUT_DIR / f"{stem}.json": json.dumps(entries, indent=2, ensure_ascii=False),
                store.OUTPUT_DIR / f"{stem}_sources.json": json.dumps(sources, indent=2, ensure_ascii=False),
                store.OUTPUT_DIR / f"{stem}.manifest.json": json.dumps(manifest, indent=2, ensure_ascii=False, default=str),
            })
        except Exception:
            # The live files are still version n, so there is no earlier version n to list.
            store.forget_version(book_id, n)
            raise
        # The trimmed-away draft belonged to the build; it no longer matches the book.
        (store.OUTPUT_DIR / f"{stem}.untrimmed.md").unlink(missing_ok=True)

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
