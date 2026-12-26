"""The build record (``<stem>.manifest.json``): the small pieces the build and
the update both use to fill it in and write it."""

from __future__ import annotations

import difflib
import json
import re
import time
from pathlib import Path
from typing import Any, Optional

from beatbook.providers import model_caps
from beatbook.providers.embed_client import get_embed_provider
from beatbook.research import research_agent as _research_mod


MANIFEST_VERSION = 1


# Cap on the stored draft-to-final diff, so a runaway revision can't bloat
# the manifest.
MAX_DIFF_CHARS = 200_000


def write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


def corpus_record(pipeline_result: Any) -> dict:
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


def draft_diff(draft: str, final: str) -> dict:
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


def title_from_markdown(md: str) -> Optional[str]:
    """The real document title is the first H1 of the generated markdown."""
    for line in md.splitlines():
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m:
            return m.group(1).strip()
    return None


def chat_effort(chat_provider: Any) -> Optional[str]:
    """The effort level the writing model runs at, or None if it takes none
    (an older Claude model, or Ollama)."""
    if type(chat_provider).__name__ != "AnthropicChatProvider":
        return None
    return model_caps.effort_for(getattr(chat_provider, "agent_model", ""))


def research_record() -> dict:
    record = dict(_research_mod.research_provider())
    if record.get("provider") == "anthropic":
        record["effort"] = model_caps.effort_for(record.get("model") or "")
    return record


def record_stage(manifest: dict, name: str, started: float) -> None:
    manifest["stages"][name] = {"started_at": started, "seconds": round(time.time() - started, 1)}


def providers_record(chat_provider, embed_model: Optional[str], web_research: bool) -> dict:
    """Which provider and model did each job, for the manifest's ``providers``."""
    return {
        "chat": {
            "provider": type(chat_provider).__name__,
            "explore_model": getattr(chat_provider, "explore_model", ""),
            "write_model": getattr(chat_provider, "agent_model", ""),
            "label_model": getattr(chat_provider, "label_model", ""),
            "normalize_model": getattr(chat_provider, "normalize_model", ""),
            "effort": chat_effort(chat_provider),
        },
        "embeddings": {"provider": get_embed_provider(), "model": embed_model},
        "research": (research_record() if web_research
                     else {"provider": None, "model": None, "skipped": True}),
    }


def close(manifest: dict, status: str, started: float) -> None:
    """Stamp the outcome and how long the whole job took."""
    manifest["status"] = status
    manifest["finished_at"] = time.time()
    manifest["seconds"] = round(manifest["finished_at"] - started, 1)
